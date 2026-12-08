package com.antigravity.whatsappcollator

import android.Manifest
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.os.PowerManager
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.MenuBook
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import coil.compose.AsyncImage
import com.antigravity.whatsappcollator.data.AppRepository
import com.antigravity.whatsappcollator.model.*
import com.antigravity.whatsappcollator.service.WhatsAppMonitorService
import com.antigravity.whatsappcollator.ui.APP_README_TEXT
import com.antigravity.whatsappcollator.ui.generateQrBitmap
import kotlinx.coroutines.launch
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class MainActivity : ComponentActivity() {

    private var serviceState = mutableStateOf<WhatsAppMonitorService?>(null)
    private var bound = false

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, binder: IBinder?) {
            val b = binder as WhatsAppMonitorService.LocalBinder
            serviceState.value = b.getService()
            bound = true
        }

        override fun onServiceDisconnected(name: ComponentName?) {
            serviceState.value = null
            bound = false
        }
    }

    private val notifPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        val intent = Intent(this, WhatsAppMonitorService::class.java)
        ContextCompat.startForegroundService(this, intent)
        bindService(intent, connection, Context.BIND_AUTO_CREATE)

        val repo = (application as CollatorApp).repository
        setContent {
            MaterialTheme(colorScheme = darkColorScheme()) {
                MainScreen(repo = repo, service = serviceState.value)
            }
        }
    }

    override fun onDestroy() {
        if (bound) {
            unbindService(connection)
            bound = false
        }
        super.onDestroy()
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MainScreen(repo: AppRepository, service: WhatsAppMonitorService?) {
    var selectedTab by remember { mutableIntStateOf(0) }
    var showReadme by remember { mutableStateOf(false) }
    val connState by repo.connectionState.collectAsState()
    val snackbarHostState = remember { SnackbarHostState() }

    val tabs = listOf("Connect", "Direct Chat", "Collator", "Backup & Settings")

    Scaffold(
        snackbarHost = { SnackbarHost(snackbarHostState) },
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text("WhatsApp Collator TT", fontWeight = FontWeight.Bold)
                        Text(
                            text = "Status: ${connState.name}",
                            style = MaterialTheme.typography.labelSmall,
                            color = if (connState == ConnectionState.CONNECTED) Color(0xFF4ADE80) else Color(0xFFFBBF24)
                        )
                    }
                },
                actions = {
                    FilledTonalButton(onClick = { showReadme = true }) {
                        Icon(Icons.AutoMirrored.Filled.MenuBook, contentDescription = "README")
                        Spacer(Modifier.width(6.dp))
                        Text("README")
                    }
                }
            )
        }
    ) { padding ->
        Column(modifier = Modifier.padding(padding).fillMaxSize()) {
            ScrollableTabRow(selectedTabIndex = selectedTab) {
                tabs.forEachIndexed { idx, title ->
                    Tab(
                        selected = selectedTab == idx,
                        onClick = { selectedTab = idx },
                        text = { Text(title) }
                    )
                }
            }

            when (selectedTab) {
                0 -> ConnectionTab(repo, service, snackbarHostState)
                1 -> DirectChatTab(repo, service, snackbarHostState)
                2 -> CollatorTab(repo, service, snackbarHostState)
                3 -> BackupSettingsTab(repo, service, snackbarHostState)
            }
        }
    }

    if (showReadme) {
        AlertDialog(
            onDismissRequest = { showReadme = false },
            title = { Text("README & Setup Guide") },
            text = {
                Column(modifier = Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                    Text(APP_README_TEXT, style = MaterialTheme.typography.bodySmall)
                }
            },
            confirmButton = {
                TextButton(onClick = { showReadme = false }) { Text("Close") }
            }
        )
    }
}

@Composable
fun ConnectionTab(
    repo: AppRepository,
    service: WhatsAppMonitorService?,
    snackbar: SnackbarHostState
) {
    val scope = rememberCoroutineScope()
    val connState by repo.connectionState.collectAsState()
    val qrCode by repo.qrCode.collectAsState()
    val pairingCode by repo.pairingCode.collectAsState()
    val settings by repo.settings.collectAsState()
    val activityLog by repo.activityLog.collectAsState()
    var phoneInput by remember { mutableStateOf("") }

    Column(
        modifier = Modifier.fillMaxSize().padding(16.dp).verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { service?.connectWhatsApp() }) { Text("Connect") }
            OutlinedButton(onClick = { service?.disconnectWhatsApp() }) { Text("Disconnect") }
        }

        if (connState != ConnectionState.CONNECTED) {
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Link with Phone Number (Recommended for Same Phone)", fontWeight = FontWeight.SemiBold)
                    OutlinedTextField(
                        value = phoneInput,
                        onValueChange = { phoneInput = it },
                        label = { Text("Phone with country code (e.g. 15551234567)") },
                        modifier = Modifier.fillMaxWidth()
                    )
                    Button(onClick = {
                        scope.launch {
                            val res = service?.requestPairingCode(phoneInput)
                            res?.onFailure { snackbar.showSnackbar(it.message ?: "Pairing error") }
                        }
                    }) { Text("Get 8-Digit Pairing Code") }

                    pairingCode?.let { code ->
                        Text(
                            "Pairing Code: $code",
                            style = MaterialTheme.typography.headlineSmall,
                            color = Color(0xFF4ADE80)
                        )
                    }
                }
            }

            qrCode?.let { qr ->
                val bmp = remember(qr) { generateQrBitmap(qr) }
                if (bmp != null) {
                    Card(modifier = Modifier.fillMaxWidth()) {
                        Column(
                            Modifier.padding(16.dp).fillMaxWidth(),
                            horizontalAlignment = Alignment.CenterHorizontally
                        ) {
                            Text("Or Scan QR Code in WhatsApp -> Linked Devices")
                            Spacer(Modifier.height(8.dp))
                            Image(
                                bitmap = bmp.asImageBitmap(),
                                contentDescription = "WhatsApp QR",
                                modifier = Modifier.size(220.dp).background(Color.White).padding(8.dp)
                            )
                        }
                    }
                }
            }
        }

        Row(verticalAlignment = Alignment.CenterVertically) {
            Switch(
                checked = settings.collatorEnabled,
                onCheckedChange = { repo.updateSettings(settings.copy(collatorEnabled = it)) }
            )
            Spacer(Modifier.width(8.dp))
            Text("Enable Background Group Auto-Collator")
        }

        Text("Live Activity", fontWeight = FontWeight.Bold)
        activityLog.take(25).forEach { line ->
            Text(line, style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
fun DirectChatTab(
    repo: AppRepository,
    service: WhatsAppMonitorService?,
    snackbar: SnackbarHostState
) {
    val scope = rememberCoroutineScope()
    var chats by remember { mutableStateOf<List<ChatTarget>>(emptyList()) }
    var filter by remember { mutableStateOf("") }
    var selectedTarget by remember { mutableStateOf<ChatTarget?>(null) }
    var manualTarget by remember { mutableStateOf("") }
    var msgInput by remember { mutableStateOf("") }
    val directMessages by repo.directMessages.collectAsState()

    Column(modifier = Modifier.fillMaxSize().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = {
                scope.launch {
                    service?.getExistingChats()
                        ?.onSuccess { chats = it }
                        ?.onFailure { snackbar.showSnackbar(it.message ?: "Not connected") }
                }
            }) { Text("Load Chats") }
        }

        OutlinedTextField(
            value = filter,
            onValueChange = { filter = it },
            label = { Text("Filter groups or contacts") },
            modifier = Modifier.fillMaxWidth()
        )

        LazyColumn(modifier = Modifier.height(150.dp)) {
            val filtered = chats.filter {
                filter.isBlank() || it.name.contains(filter, ignoreCase = true) || it.jid.contains(filter)
            }
            items(filtered) { chat ->
                TextButton(onClick = {
                    selectedTarget = chat
                    manualTarget = ""
                }) {
                    Text(chat.name)
                }
            }
        }

        OutlinedTextField(
            value = manualTarget,
            onValueChange = { manualTarget = it },
            label = { Text("Or enter phone (15551234567) / JID") },
            modifier = Modifier.fillMaxWidth()
        )

        val activeJid = manualTarget.trim().let { raw ->
            if (raw.isNotEmpty()) {
                if (raw.contains("@")) raw else "${raw.filter(Char::isDigit)}@s.whatsapp.net"
            } else {
                selectedTarget?.jid.orEmpty()
            }
        }

        Text("Target: ${selectedTarget?.name ?: activeJid.ifEmpty { "None selected" }}", fontWeight = FontWeight.SemiBold)

        LazyColumn(modifier = Modifier.weight(1f).fillMaxWidth()) {
            val msgs = directMessages.filter { activeJid.isEmpty() || it.chatJid == activeJid }
            items(msgs) { m ->
                Text("${m.senderName}: ${m.text}", style = MaterialTheme.typography.bodySmall)
            }
        }

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = msgInput,
                onValueChange = { msgInput = it },
                label = { Text("Message") },
                modifier = Modifier.weight(1f)
            )
            Button(onClick = {
                if (activeJid.isBlank() || msgInput.isBlank()) return@Button
                val txt = msgInput.trim()
                scope.launch {
                    service?.sendDirectText(activeJid, txt)
                        ?.onSuccess { msgInput = "" }
                        ?.onFailure { snackbar.showSnackbar(it.message ?: "Send failed") }
                }
            }) { Text("Send") }
        }
    }
}

@Composable
fun CollatorTab(
    repo: AppRepository,
    service: WhatsAppMonitorService?,
    snackbar: SnackbarHostState
) {
    val scope = rememberCoroutineScope()
    val lists by repo.lists.collectAsState()
    val rules by repo.rules.collectAsState()
    val groupMessages by repo.groupMessages.collectAsState()

    var newListName by remember { mutableStateOf("") }
    var joinedGroups by remember { mutableStateOf<List<ChatTarget>>(emptyList()) }
    var existingChats by remember { mutableStateOf<List<ChatTarget>>(emptyList()) }
    var wizardIdx by remember { mutableIntStateOf(-1) }
    var wizardListName by remember { mutableStateOf("") }

    // Edit List modal state
    var editingListName by remember { mutableStateOf<String?>(null) }

    // Rule builder state
    var ruleListName by remember { mutableStateOf("") }
    var selectedActions by remember { mutableStateOf(setOf(ActionType.FORWARD)) }
    var selectedReceivers by remember { mutableStateOf<List<ChatTarget>>(emptyList()) }
    var manualReceiver by remember { mutableStateOf("") }

    // Live stream state
    var streamListName by remember { mutableStateOf("") }
    var autoScroll by remember { mutableStateOf(false) }
    val streamScrollState = rememberLazyListState()

    Column(
        modifier = Modifier.fillMaxSize().padding(16.dp).verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        Text("1. Group Lists", fontWeight = FontWeight.Bold)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = newListName,
                onValueChange = { newListName = it },
                label = { Text("New list name") },
                modifier = Modifier.weight(1f)
            )
            Button(onClick = {
                if (newListName.isNotBlank()) {
                    repo.createList(newListName)
                    if (ruleListName.isBlank()) ruleListName = newListName.trim()
                    if (streamListName.isBlank()) streamListName = newListName.trim()
                    newListName = ""
                }
            }) { Text("Create") }
        }

        Button(onClick = {
            scope.launch {
                service?.getJoinedGroups()
                    ?.onSuccess {
                        joinedGroups = it
                        wizardIdx = if (it.isNotEmpty()) 0 else -1
                        if (wizardListName.isBlank()) wizardListName = lists.keys.firstOrNull().orEmpty()
                    }
                    ?.onFailure { snackbar.showSnackbar(it.message ?: "Connect WhatsApp first") }
            }
        }) { Text("Load Joined Groups (Wizard)") }

        if (wizardIdx in joinedGroups.indices) {
            val g = joinedGroups[wizardIdx]
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Group ${wizardIdx + 1}/${joinedGroups.size}: ${g.name}", fontWeight = FontWeight.SemiBold)
                    Text(g.jid, style = MaterialTheme.typography.labelSmall)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(onClick = {
                            val targetList = wizardListName.ifBlank { lists.keys.firstOrNull().orEmpty() }
                            if (targetList.isNotBlank()) {
                                repo.addGroupToList(targetList, g)
                                wizardIdx++
                            }
                        }) { Text("Add to ${wizardListName.ifBlank { lists.keys.firstOrNull() ?: "List" }}") }
                        OutlinedButton(onClick = { wizardIdx++ }) { Text("Skip") }
                    }
                }
            }
        }

        lists.values.forEach { gl ->
            Card(modifier = Modifier.fillMaxWidth()) {
                Row(
                    Modifier.padding(10.dp).fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("${gl.name} (${gl.groups.size})", fontWeight = FontWeight.SemiBold)
                        IconButton(onClick = { editingListName = gl.name }) {
                            Icon(Icons.Default.Edit, contentDescription = "Edit ${gl.name}")
                        }
                    }
                    TextButton(onClick = { repo.deleteList(gl.name) }) { Text("Delete") }
                }
            }
        }

        HorizontalDivider()
        Text("2. Trigger Rules", fontWeight = FontWeight.Bold)
        if (lists.isNotEmpty()) {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                lists.keys.forEach { lname ->
                    FilterChip(
                        selected = ruleListName == lname,
                        onClick = { ruleListName = lname },
                        label = { Text(lname) }
                    )
                }
            }
        }
        ActionType.entries.forEach { act ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(
                    checked = act in selectedActions,
                    onCheckedChange = { checked ->
                        selectedActions = if (checked) selectedActions + act else selectedActions - act
                    }
                )
                Text(act.label, style = MaterialTheme.typography.bodySmall)
            }
        }

        Button(onClick = {
            scope.launch {
                service?.getExistingChats()
                    ?.onSuccess { existingChats = it }
                    ?.onFailure { snackbar.showSnackbar(it.message ?: "Connect WhatsApp first") }
            }
        }) { Text("Load Existing Chats for Receivers") }

        existingChats.take(15).forEach { c ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                val checked = selectedReceivers.any { it.jid == c.jid }
                Checkbox(
                    checked = checked,
                    onCheckedChange = { add ->
                        selectedReceivers = if (add) selectedReceivers + c else selectedReceivers.filterNot { it.jid == c.jid }
                    }
                )
                Text(c.name, style = MaterialTheme.typography.bodySmall)
            }
        }

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(
                value = manualReceiver,
                onValueChange = { manualReceiver = it },
                label = { Text("Manual phone or JID") },
                modifier = Modifier.weight(1f)
            )
            Button(onClick = {
                val raw = manualReceiver.trim()
                if (raw.isNotEmpty()) {
                    val jid = if (raw.contains("@")) raw else "${raw.filter(Char::isDigit)}@s.whatsapp.net"
                    selectedReceivers = selectedReceivers + ChatTarget(jid, raw)
                    manualReceiver = ""
                }
            }) { Text("Add") }
        }

        Button(onClick = {
            val targetList = ruleListName.ifBlank { lists.keys.firstOrNull().orEmpty() }
            if (targetList.isNotBlank() && selectedActions.isNotEmpty()) {
                val acts = selectedActions.map { RuleAction(it, receivers = selectedReceivers) }
                repo.addRule(targetList, acts)
            }
        }) { Text("Save Rule") }

        rules.forEach { r ->
            Card(modifier = Modifier.fillMaxWidth()) {
                Row(
                    Modifier.padding(10.dp).fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text("${r.listName} -> ${r.actions.joinToString { it.actionType.key }}")
                    Row {
                        TextButton(onClick = { repo.toggleRule(r.id) }) {
                            Text(if (r.enabled) "Disable" else "Enable")
                        }
                        TextButton(onClick = { repo.deleteRule(r.id) }) { Text("Delete") }
                    }
                }
            }
        }

        HorizontalDivider()
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text("3. Live Collated Stream", fontWeight = FontWeight.Bold)
            if (streamListName.isNotBlank()) {
                OutlinedButton(onClick = { editingListName = streamListName }) {
                    Icon(Icons.Default.Edit, contentDescription = "Edit List")
                    Spacer(Modifier.width(4.dp))
                    Text("Edit List")
                }
            }
        }

        Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            lists.keys.forEach { lname ->
                FilterChip(
                    selected = streamListName == lname,
                    onClick = { streamListName = lname },
                    label = { Text(lname) }
                )
            }
        }

        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(checked = autoScroll, onCheckedChange = { autoScroll = it })
            Text("Auto-scroll (off by default)")
        }

        val activeGroupJids = lists[streamListName]?.groups?.map { it.jid }?.toSet().orEmpty()
        val streamItems = groupMessages.filter { it.chatJid in activeGroupJids }

        LaunchedEffect(streamItems.size, autoScroll) {
            if (autoScroll && streamItems.isNotEmpty()) {
                streamScrollState.animateScrollToItem(streamItems.lastIndex)
            }
        }

        LazyColumn(
            state = streamScrollState,
            modifier = Modifier.fillMaxWidth().height(300.dp).background(Color(0xFF0B1220)).padding(8.dp)
        ) {
            items(streamItems, key = { it.msgId + it.timestampMs }) { m ->
                val timeStr = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date(m.timestampMs))
                Column(Modifier.padding(vertical = 4.dp)) {
                    Text("[$timeStr] [${m.chatName}] ${m.senderName}: ${m.text}", style = MaterialTheme.typography.bodySmall)
                    if (m.mediaKind == "image" && m.mediaPath.isNotBlank()) {
                        AsyncImage(
                            model = File(m.mediaPath),
                            contentDescription = "Image",
                            modifier = Modifier.height(140.dp).padding(top = 4.dp)
                        )
                    }
                }
            }
        }
    }

    editingListName?.let { lname ->
        EditListDialog(
            listName = lname,
            currentGroups = lists[lname]?.groups.orEmpty(),
            allGroups = joinedGroups,
            onLoadGroups = {
                scope.launch {
                    service?.getJoinedGroups()?.onSuccess { joinedGroups = it }
                }
            },
            onSave = { updated ->
                repo.setListGroups(lname, updated)
                editingListName = null
            },
            onCancel = { editingListName = null }
        )
    }
}

@Composable
fun EditListDialog(
    listName: String,
    currentGroups: List<ChatTarget>,
    allGroups: List<ChatTarget>,
    onLoadGroups: () -> Unit,
    onSave: (List<ChatTarget>) -> Unit,
    onCancel: () -> Unit
) {
    LaunchedEffect(listName) {
        if (allGroups.isEmpty()) onLoadGroups()
    }
    val merged = remember(allGroups, currentGroups) {
        (allGroups + currentGroups).distinctBy { it.jid }
    }
    var checkedJids by remember(listName) {
        mutableStateOf(currentGroups.map { it.jid }.toSet())
    }

    AlertDialog(
        onDismissRequest = onCancel,
        title = { Text("Edit List: $listName") },
        text = {
            LazyColumn(modifier = Modifier.height(320.dp)) {
                items(merged) { g ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(
                            checked = g.jid in checkedJids,
                            onCheckedChange = { c ->
                                checkedJids = if (c) checkedJids + g.jid else checkedJids - g.jid
                            }
                        )
                        Text(g.name, style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        },
        confirmButton = {
            Button(onClick = { onSave(merged.filter { it.jid in checkedJids }) }) { Text("Save") }
        },
        dismissButton = {
            OutlinedButton(onClick = onCancel) { Text("Cancel") }
        }
    )
}

@Composable
fun BackupSettingsTab(
    repo: AppRepository,
    service: WhatsAppMonitorService?,
    snackbar: SnackbarHostState
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val settings by repo.settings.collectAsState()
    var exportedUrls by remember { mutableStateOf<List<String>>(emptyList()) }
    var skippedCount by remember { mutableIntStateOf(0) }
    var cacheLimitInput by remember { mutableStateOf(settings.maxMediaCacheMb.toString()) }

    val saveFileLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.CreateDocument("text/plain")
    ) { uri: Uri? ->
        if (uri != null) {
            context.contentResolver.openOutputStream(uri)?.use { out ->
                out.write((exportedUrls.joinToString("\n") + "\n").toByteArray())
            }
        }
    }

    Column(
        modifier = Modifier.fillMaxSize().padding(16.dp).verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        Text("Backup Admin Group Invite URLs", fontWeight = FontWeight.Bold)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = {
                scope.launch {
                    service?.exportGroupLinks()
                        ?.onSuccess { (urls, skipped) ->
                            exportedUrls = urls
                            skippedCount = skipped
                        }
                        ?.onFailure { snackbar.showSnackbar(it.message ?: "Connect WhatsApp first") }
                }
            }) { Text("Export Group URLs") }

            if (exportedUrls.isNotEmpty()) {
                OutlinedButton(onClick = { saveFileLauncher.launch("group_links.txt") }) {
                    Text("Save group_links.txt")
                }
            }
        }

        if (exportedUrls.isNotEmpty() || skippedCount > 0) {
            Text("Exported ${exportedUrls.size} URL(s) ($skippedCount skipped — non-admin).")
            Text(exportedUrls.joinToString("\n"), style = MaterialTheme.typography.bodySmall)
        }

        HorizontalDivider()
        Text("Background & Cache Settings", fontWeight = FontWeight.Bold)

        Row(verticalAlignment = Alignment.CenterVertically) {
            Switch(
                checked = settings.autoStartOnBoot,
                onCheckedChange = { repo.updateSettings(settings.copy(autoStartOnBoot = it)) }
            )
            Spacer(Modifier.width(8.dp))
            Text("Auto-start background worker on reboot")
        }

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = cacheLimitInput,
                onValueChange = { cacheLimitInput = it },
                label = { Text("Max Media Cache (MB)") },
                modifier = Modifier.weight(1f)
            )
            Button(onClick = {
                val mb = cacheLimitInput.toIntOrNull()?.coerceAtLeast(10) ?: 200
                repo.updateSettings(settings.copy(maxMediaCacheMb = mb))
            }) { Text("Apply") }
        }

        Button(onClick = {
            val pm = context.getSystemService(Context.POWER_SERVICE) as PowerManager
            if (!pm.isIgnoringBatteryOptimizations(context.packageName)) {
                val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                    data = Uri.parse("package:${context.packageName}")
                }
                context.startActivity(intent)
            } else {
                scope.launch { snackbar.showSnackbar("Battery optimization already disabled.") }
            }
        }) { Text("Disable Battery Optimization (24/7 Run)") }
    }
}
