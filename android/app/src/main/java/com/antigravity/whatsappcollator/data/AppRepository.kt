package com.antigravity.whatsappcollator.data

import android.content.Context
import com.antigravity.whatsappcollator.model.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID

class AppRepository(private val context: Context) {

    private val configFile = File(context.filesDir, "collator_config.json")
    private val settingsFile = File(context.filesDir, "app_settings.json")
    val mediaDir: File = File(context.filesDir, "media_cache").apply { mkdirs() }
    val dbPath: String = File(context.filesDir, "whatsapp_android.db").absolutePath

    private val _connectionState = MutableStateFlow(ConnectionState.DISCONNECTED)
    val connectionState: StateFlow<ConnectionState> = _connectionState.asStateFlow()

    private val _qrCode = MutableStateFlow<String?>(null)
    val qrCode: StateFlow<String?> = _qrCode.asStateFlow()

    private val _pairingCode = MutableStateFlow<String?>(null)
    val pairingCode: StateFlow<String?> = _pairingCode.asStateFlow()

    private val _myJid = MutableStateFlow<String?>(null)
    val myJid: StateFlow<String?> = _myJid.asStateFlow()

    private val _lists = MutableStateFlow<Map<String, GroupList>>(emptyMap())
    val lists: StateFlow<Map<String, GroupList>> = _lists.asStateFlow()

    private val _rules = MutableStateFlow<List<CollatorRule>>(emptyList())
    val rules: StateFlow<List<CollatorRule>> = _rules.asStateFlow()

    private val _settings = MutableStateFlow(AppSettings())
    val settings: StateFlow<AppSettings> = _settings.asStateFlow()

    private val _groupMessages = MutableStateFlow<List<CollatedMessage>>(emptyList())
    val groupMessages: StateFlow<List<CollatedMessage>> = _groupMessages.asStateFlow()

    private val _directMessages = MutableStateFlow<List<CollatedMessage>>(emptyList())
    val directMessages: StateFlow<List<CollatedMessage>> = _directMessages.asStateFlow()

    private val _activityLog = MutableStateFlow<List<String>>(emptyList())
    val activityLog: StateFlow<List<String>> = _activityLog.asStateFlow()

    private val seenMsgIds = LinkedHashSet<String>()
    private val sentMsgIds = LinkedHashSet<String>()

    init {
        loadConfig()
        loadSettings()
    }

    fun setConnectionState(state: ConnectionState) {
        _connectionState.value = state
    }

    fun setQrCode(code: String?) {
        _qrCode.value = code
        if (code != null) _connectionState.value = ConnectionState.QR_READY
    }

    fun setPairingCode(code: String?) {
        _pairingCode.value = code
        if (code != null) _connectionState.value = ConnectionState.PAIRING_CODE_READY
    }

    fun setConnected(jid: String) {
        _myJid.value = jid
        _qrCode.value = null
        _pairingCode.value = null
        _connectionState.value = ConnectionState.CONNECTED
    }

    @Synchronized
    fun markSent(msgId: String) {
        if (msgId.isNotBlank()) {
            sentMsgIds.add(msgId)
            if (sentMsgIds.size > 2000) {
                sentMsgIds.remove(sentMsgIds.first())
            }
        }
    }

    @Synchronized
    fun shouldProcessIncoming(msgId: String): Boolean {
        if (msgId.isBlank()) return true
        if (sentMsgIds.contains(msgId) || seenMsgIds.contains(msgId)) return false
        seenMsgIds.add(msgId)
        if (seenMsgIds.size > 2000) {
            seenMsgIds.remove(seenMsgIds.first())
        }
        return true
    }

    fun logActivity(line: String) {
        _activityLog.value = (listOf(line) + _activityLog.value).take(100)
    }

    fun addGroupMessage(msg: CollatedMessage) {
        // Append at end to preserve exact arrival order
        _groupMessages.value = (_groupMessages.value + msg).takeLast(500)
        pruneMediaCache()
    }

    fun addDirectMessage(msg: CollatedMessage) {
        _directMessages.value = (_directMessages.value + msg).takeLast(300)
    }

    fun createList(name: String) {
        val clean = name.trim()
        if (clean.isEmpty()) return
        val cur = _lists.value.toMutableMap()
        if (!cur.containsKey(clean)) {
            cur[clean] = GroupList(clean)
            _lists.value = cur
            saveConfig()
        }
    }

    fun addGroupToList(listName: String, group: ChatTarget) {
        val cur = _lists.value.toMutableMap()
        val existing = cur[listName] ?: GroupList(listName)
        if (existing.groups.none { it.jid == group.jid }) {
            cur[listName] = existing.copy(groups = existing.groups + group)
            _lists.value = cur
            saveConfig()
        }
    }

    fun setListGroups(listName: String, groups: List<ChatTarget>) {
        val cur = _lists.value.toMutableMap()
        cur[listName] = GroupList(listName, groups.distinctBy { it.jid })
        _lists.value = cur
        saveConfig()
    }

    fun deleteList(listName: String) {
        val cur = _lists.value.toMutableMap()
        cur.remove(listName)
        _lists.value = cur
        _rules.value = _rules.value.filterNot { it.listName == listName }
        saveConfig()
    }

    fun addRule(listName: String, actions: List<RuleAction>) {
        val rule = CollatorRule(
            id = UUID.randomUUID().toString().take(8),
            listName = listName,
            actions = actions,
            enabled = true
        )
        _rules.value = _rules.value + rule
        saveConfig()
    }

    fun toggleRule(ruleId: String) {
        _rules.value = _rules.value.map {
            if (it.id == ruleId) it.copy(enabled = !it.enabled) else it
        }
        saveConfig()
    }

    fun deleteRule(ruleId: String) {
        _rules.value = _rules.value.filterNot { it.id == ruleId }
        saveConfig()
    }

    fun getMatchingRules(groupJid: String): List<Pair<GroupList, CollatorRule>> {
        val listsMap = _lists.value
        return _rules.value.mapNotNull { rule ->
            if (!rule.enabled) return@mapNotNull null
            val gl = listsMap[rule.listName] ?: return@mapNotNull null
            if (gl.groups.any { it.jid == groupJid }) gl to rule else null
        }
    }

    fun updateSettings(newSettings: AppSettings) {
        _settings.value = newSettings
        val obj = JSONObject().apply {
            put("autoStartOnBoot", newSettings.autoStartOnBoot)
            put("collatorEnabled", newSettings.collatorEnabled)
            put("maxMediaCacheMb", newSettings.maxMediaCacheMb)
        }
        settingsFile.writeText(obj.toString(2))
        pruneMediaCache()
    }

    private fun pruneMediaCache() {
        val maxBytes = _settings.value.maxMediaCacheMb.toLong() * 1024L * 1024L
        if (maxBytes <= 0L) return
        val files = mediaDir.listFiles()?.sortedBy { it.lastModified() } ?: return
        var total = files.sumOf { it.length() }
        for (f in files) {
            if (total <= maxBytes) break
            val len = f.length()
            if (f.delete()) total -= len
        }
    }

    private fun saveConfig() {
        val listsObj = JSONObject()
        _lists.value.forEach { (name, gl) ->
            val arr = JSONArray()
            gl.groups.forEach { g ->
                arr.put(JSONObject().put("jid", g.jid).put("name", g.name))
            }
            listsObj.put(name, JSONObject().put("name", name).put("groups", arr))
        }

        val rulesArr = JSONArray()
        _rules.value.forEach { r ->
            val actArr = JSONArray()
            r.actions.forEach { a ->
                val recArr = JSONArray()
                a.receivers.forEach { rec ->
                    recArr.put(JSONObject().put("jid", rec.jid).put("name", rec.name))
                }
                actArr.put(
                    JSONObject()
                        .put("actionType", a.actionType.key)
                        .put("receivers", recArr)
                        .put("emoji", a.emoji)
                        .put("batchMinutes", a.batchMinutes)
                        .put("logPath", a.logPath)
                )
            }
            rulesArr.put(
                JSONObject()
                    .put("id", r.id)
                    .put("listName", r.listName)
                    .put("enabled", r.enabled)
                    .put("actions", actArr)
            )
        }

        val root = JSONObject().put("lists", listsObj).put("rules", rulesArr)
        configFile.writeText(root.toString(2))
    }

    private fun loadConfig() {
        if (!configFile.exists()) return
        runCatching {
            val root = JSONObject(configFile.readText())
            val listsObj = root.optJSONObject("lists") ?: JSONObject()
            val loadedLists = mutableMapOf<String, GroupList>()
            listsObj.keys().forEach { name ->
                val obj = listsObj.getJSONObject(name)
                val arr = obj.optJSONArray("groups") ?: JSONArray()
                val groups = (0 until arr.length()).map { i ->
                    val g = arr.getJSONObject(i)
                    ChatTarget(g.getString("jid"), g.getString("name"))
                }
                loadedLists[name] = GroupList(name, groups)
            }
            _lists.value = loadedLists

            val rulesArr = root.optJSONArray("rules") ?: JSONArray()
            val loadedRules = (0 until rulesArr.length()).map { i ->
                val r = rulesArr.getJSONObject(i)
                val actArr = r.optJSONArray("actions") ?: JSONArray()
                val actions = (0 until actArr.length()).map { j ->
                    val a = actArr.getJSONObject(j)
                    val recArr = a.optJSONArray("receivers") ?: JSONArray()
                    val receivers = (0 until recArr.length()).map { k ->
                        val rec = recArr.getJSONObject(k)
                        ChatTarget(rec.getString("jid"), rec.getString("name"))
                    }
                    val typeKey = a.getString("actionType")
                    val actionType = ActionType.entries.firstOrNull { it.key == typeKey } ?: ActionType.FORWARD
                    RuleAction(
                        actionType = actionType,
                        receivers = receivers,
                        emoji = a.optString("emoji", "👍"),
                        batchMinutes = a.optInt("batchMinutes", 15),
                        logPath = a.optString("logPath", "collated_messages.jsonl")
                    )
                }
                CollatorRule(
                    id = r.getString("id"),
                    listName = r.getString("listName"),
                    actions = actions,
                    enabled = r.optBoolean("enabled", true)
                )
            }
            _rules.value = loadedRules
        }
    }

    private fun loadSettings() {
        if (!settingsFile.exists()) return
        runCatching {
            val obj = JSONObject(settingsFile.readText())
            _settings.value = AppSettings(
                autoStartOnBoot = obj.optBoolean("autoStartOnBoot", true),
                collatorEnabled = obj.optBoolean("collatorEnabled", true),
                maxMediaCacheMb = obj.optInt("maxMediaCacheMb", 200)
            )
        }
    }
}
