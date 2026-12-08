package com.antigravity.whatsappcollator.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Binder
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.work.*
import com.antigravity.whatsappcollator.CollatorApp
import com.antigravity.whatsappcollator.MainActivity
import com.antigravity.whatsappcollator.data.AppRepository
import com.antigravity.whatsappcollator.model.*
import kotlinx.coroutines.*
import org.json.JSONArray
import org.json.JSONObject
import wabridge.Bridge
import wabridge.EventListener
import wabridge.Wabridge
import java.io.File
import java.util.concurrent.TimeUnit

class WhatsAppMonitorService : Service() {

    inner class LocalBinder : Binder() {
        fun getService(): WhatsAppMonitorService = this@WhatsAppMonitorService
    }

    private val binder = LocalBinder()
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var repo: AppRepository
    private var bridge: Bridge? = null

    private val digestBuffers = mutableMapOf<String, MutableList<String>>()
    private val digestLastFlush = mutableMapOf<String, Long>()
    private var digestJob: Job? = null

    override fun onCreate() {
        super.onCreate()
        repo = (application as CollatorApp).repository
        createNotificationChannel()
        startForeground(NOTIF_ID, buildNotification("WhatsApp Collator active"))
        scheduleWatchdog()
        startDigestLoop()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_DISCONNECT) {
            disconnectWhatsApp()
        } else {
            connectWhatsApp()
        }
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder = binder

    override fun onDestroy() {
        digestJob?.cancel()
        serviceScope.cancel()
        bridge?.stop()
        super.onDestroy()
    }

    fun connectWhatsApp() {
        serviceScope.launch {
            if (bridge?.isConnected == true) return@launch
            repo.setConnectionState(ConnectionState.CONNECTING)
            repo.logActivity("Connecting to WhatsApp...")
            val b = bridge ?: Wabridge.newBridge(repo.mediaDir.absolutePath).also { bridge = it }
            runCatching {
                b.start(repo.dbPath, object : EventListener {
                    override fun onQRCode(code: String) {
                        repo.setQrCode(code)
                        repo.logActivity("QR code ready to scan.")
                        updateNotification("Scan QR code to link WhatsApp")
                    }

                    override fun onPairingCode(code: String) {
                        repo.setPairingCode(code)
                        repo.logActivity("Pairing code ready: $code")
                    }

                    override fun onConnected(myJid: String) {
                        repo.setConnected(myJid)
                        repo.logActivity("Connected as $myJid")
                        updateNotification("Connected • ${repo.lists.value.size} list(s)")
                    }

                    override fun onDisconnected(reason: String) {
                        repo.setConnectionState(ConnectionState.DISCONNECTED)
                        repo.logActivity("Disconnected: $reason")
                        updateNotification("Disconnected ($reason)")
                    }

                    override fun onMessage(msgJson: String) {
                        handleIncomingJson(msgJson)
                    }

                    override fun onError(message: String) {
                        repo.logActivity("Error: $message")
                    }
                })
            }.onFailure { err ->
                repo.setConnectionState(ConnectionState.DISCONNECTED)
                repo.logActivity("Connect error: ${err.message}")
            }
        }
    }

    fun disconnectWhatsApp() {
        serviceScope.launch {
            bridge?.stop()
            repo.setConnectionState(ConnectionState.DISCONNECTED)
            repo.setQrCode(null)
            repo.setPairingCode(null)
            repo.logActivity("Disconnected by user.")
            updateNotification("Disconnected")
        }
    }

    suspend fun requestPairingCode(phoneNumber: String): Result<String> = withContext(Dispatchers.IO) {
        runCatching {
            val b = bridge ?: throw IllegalStateException("Tap Connect first before requesting pairing code")
            val digits = phoneNumber.filter { it.isDigit() }
            b.requestPairingCode(digits)
        }
    }

    suspend fun getJoinedGroups(): Result<List<ChatTarget>> = withContext(Dispatchers.IO) {
        runCatching {
            val b = bridge ?: throw IllegalStateException("Not connected")
            val arr = JSONArray(b.joinedGroups)
            (0 until arr.length()).map { i ->
                val o = arr.getJSONObject(i)
                ChatTarget(o.getString("jid"), o.getString("name"))
            }
        }
    }

    suspend fun getExistingChats(): Result<List<ChatTarget>> = withContext(Dispatchers.IO) {
        runCatching {
            val b = bridge ?: throw IllegalStateException("Not connected")
            val arr = JSONArray(b.existingChats)
            (0 until arr.length()).map { i ->
                val o = arr.getJSONObject(i)
                ChatTarget(o.getString("jid"), o.getString("name"))
            }
        }
    }

    suspend fun sendDirectText(jid: String, text: String): Result<Unit> = withContext(Dispatchers.IO) {
        runCatching {
            val b = bridge ?: throw IllegalStateException("Not connected")
            val id = b.sendText(jid, text)
            repo.markSent(id)
            repo.addDirectMessage(
                CollatedMessage(
                    msgId = id,
                    chatJid = jid,
                    chatName = jid,
                    senderJid = repo.myJid.value ?: "",
                    senderName = "Me",
                    isGroup = jid.endsWith("@g.us"),
                    isFromMe = true,
                    text = text
                )
            )
            Unit
        }
    }

    suspend fun exportGroupLinks(): Result<Pair<List<String>, Int>> = withContext(Dispatchers.IO) {
        runCatching {
            val b = bridge ?: throw IllegalStateException("Not connected")
            val obj = JSONObject(b.exportGroupLinks())
            val arr = obj.getJSONArray("urls")
            val urls = (0 until arr.length()).map { i -> arr.getString(i) }
            urls to obj.optInt("skipped", 0)
        }
    }

    private fun handleIncomingJson(msgJson: String) {
        val obj = JSONObject(msgJson)
        val msgId = obj.optString("msg_id")
        if (!repo.shouldProcessIncoming(msgId)) return

        val msg = CollatedMessage(
            msgId = msgId,
            chatJid = obj.optString("chat_jid"),
            chatName = obj.optString("chat_name"),
            senderJid = obj.optString("sender_jid"),
            senderName = obj.optString("sender_name"),
            isGroup = obj.optBoolean("is_group"),
            isFromMe = obj.optBoolean("is_from_me"),
            text = obj.optString("text"),
            mediaKind = obj.optString("media_kind"),
            mediaPath = obj.optString("media_path"),
            mediaMime = obj.optString("media_mime"),
            caption = obj.optString("caption"),
            filename = obj.optString("filename"),
            ptt = obj.optBoolean("ptt"),
            timestampMs = obj.optLong("timestamp_ms", System.currentTimeMillis())
        )

        if (msg.isGroup) {
            repo.addGroupMessage(msg)
            if (repo.settings.value.collatorEnabled) {
                executeMatchingRules(msg)
            }
        } else {
            repo.addDirectMessage(msg)
        }
    }

    private fun executeMatchingRules(msg: CollatedMessage) {
        val matches = repo.getMatchingRules(msg.chatJid)
        if (matches.isEmpty()) return

        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        val wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "WhatsappCollator::ForwardLock")
        wakeLock.acquire(30_000L)
        try {
            val b = bridge ?: return
            val formatted = "[${msg.chatName}] ${msg.senderName}: ${msg.text}"
            repo.logActivity("Trigger: $formatted")

            for ((gl, rule) in matches) {
                rule.actions.forEachIndexed { idx, action ->
                    runCatching {
                        when (action.actionType) {
                            ActionType.FORWARD -> {
                                action.receivers.forEach { rec ->
                                    if (msg.mediaPath.isNotBlank() && File(msg.mediaPath).exists()) {
                                        val cap = "[${msg.chatName}] ${msg.senderName}" +
                                            if (msg.caption.isNotBlank()) ": ${msg.caption}" else ""
                                        if (msg.mediaKind == "audio") {
                                            val hId = b.sendText(rec.jid, cap)
                                            repo.markSent(hId)
                                        }
                                        val mId = b.sendMedia(
                                            rec.jid,
                                            msg.mediaKind,
                                            msg.mediaPath,
                                            cap,
                                            msg.mediaMime,
                                            msg.filename,
                                            msg.ptt
                                        )
                                        repo.markSent(mId)
                                    } else {
                                        val sentId = b.sendText(rec.jid, formatted)
                                        repo.markSent(sentId)
                                    }
                                }
                            }
                            ActionType.DIGEST -> {
                                val key = "${rule.id}:$idx"
                                synchronized(digestBuffers) {
                                    digestBuffers.getOrPut(key) { mutableListOf() }.add(formatted)
                                    digestLastFlush.putIfAbsent(key, System.currentTimeMillis())
                                }
                            }
                            ActionType.REACT_EMOJI -> {
                                b.sendReaction(msg.chatJid, msg.senderJid, msg.msgId, action.emoji)
                            }
                            ActionType.LOG_FILE -> {
                                val entry = JSONObject()
                                    .put("timestampMs", msg.timestampMs)
                                    .put("list", gl.name)
                                    .put("group", msg.chatName)
                                    .put("sender", msg.senderName)
                                    .put("text", msg.text)
                                File(filesDir, action.logPath).appendText(entry.toString() + "\n")
                            }
                        }
                    }.onFailure { err ->
                        repo.logActivity("Action ${action.actionType.key} failed: ${err.message}")
                    }
                }
            }
        } finally {
            if (wakeLock.isHeld) wakeLock.release()
        }
    }

    private fun startDigestLoop() {
        digestJob = serviceScope.launch {
            while (isActive) {
                delay(30_000L)
                val b = bridge ?: continue
                if (!b.isConnected) continue
                val now = System.currentTimeMillis()
                repo.rules.value.filter { it.enabled }.forEach { rule ->
                    rule.actions.forEachIndexed { idx, action ->
                        if (action.actionType != ActionType.DIGEST) return@forEachIndexed
                        val key = "${rule.id}:$idx"
                        val batch: String? = synchronized(digestBuffers) {
                            val buf = digestBuffers[key]
                            val last = digestLastFlush[key] ?: now
                            if (!buf.isNullOrEmpty() && now - last >= action.batchMinutes * 60_000L) {
                                val joined = buf.joinToString("\n\n")
                                val count = buf.size
                                buf.clear()
                                digestLastFlush[key] = now
                                "=== Collated Digest (${rule.listName}, $count msg) ===\n$joined"
                            } else null
                        }
                        if (batch != null) {
                            action.receivers.forEach { rec ->
                                runCatching {
                                    val id = b.sendText(rec.jid, batch)
                                    repo.markSent(id)
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    private fun scheduleWatchdog() {
        val req = PeriodicWorkRequestBuilder<WatchdogWorker>(15, TimeUnit.MINUTES).build()
        WorkManager.getInstance(this).enqueueUniquePeriodicWork(
            "wa_collator_watchdog",
            ExistingPeriodicWorkPolicy.KEEP,
            req
        )
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val chan = NotificationChannel(
                CHANNEL_ID,
                "WhatsApp Collator Service",
                NotificationManager.IMPORTANCE_LOW
            )
            getSystemService(NotificationManager::class.java).createNotificationChannel(chan)
        }
    }

    private fun buildNotification(text: String): Notification {
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("WhatsApp Collator TT")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.stat_notify_chat)
            .setContentIntent(openIntent)
            .setOngoing(true)
            .build()
    }

    private fun updateNotification(text: String) {
        getSystemService(NotificationManager::class.java).notify(NOTIF_ID, buildNotification(text))
    }

    companion object {
        const val CHANNEL_ID = "wa_collator_channel"
        const val NOTIF_ID = 1001
        const val ACTION_DISCONNECT = "com.antigravity.whatsappcollator.DISCONNECT"
    }
}

class WatchdogWorker(ctx: Context, params: WorkerParameters) : Worker(ctx, params) {
    override fun doWork(): Result {
        val intent = Intent(applicationContext, WhatsAppMonitorService::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            applicationContext.startForegroundService(intent)
        } else {
            applicationContext.startService(intent)
        }
        return Result.success()
    }
}
