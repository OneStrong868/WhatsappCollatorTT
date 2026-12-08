package com.antigravity.whatsappcollator.model

enum class ConnectionState {
    DISCONNECTED,
    CONNECTING,
    QR_READY,
    PAIRING_CODE_READY,
    CONNECTED
}

enum class ActionType(val key: String, val label: String) {
    FORWARD("forward", "Forward each new message (text & media) immediately"),
    DIGEST("digest", "Collate messages and forward periodic batch digest"),
    REACT_EMOJI("react_emoji", "React with an emoji on the triggering message"),
    LOG_FILE("log_file", "Append triggering messages to local JSONL log")
}

data class ChatTarget(
    val jid: String,
    val name: String
)

data class GroupList(
    val name: String,
    val groups: List<ChatTarget> = emptyList()
)

data class RuleAction(
    val actionType: ActionType,
    val receivers: List<ChatTarget> = emptyList(),
    val emoji: String = "👍",
    val batchMinutes: Int = 15,
    val logPath: String = "collated_messages.jsonl"
)

data class CollatorRule(
    val id: String,
    val listName: String,
    val actions: List<RuleAction> = emptyList(),
    val enabled: Boolean = true
)

data class CollatedMessage(
    val msgId: String,
    val chatJid: String,
    val chatName: String,
    val senderJid: String,
    val senderName: String,
    val isGroup: Boolean,
    val isFromMe: Boolean,
    val text: String,
    val mediaKind: String = "",
    val mediaPath: String = "",
    val mediaMime: String = "",
    val caption: String = "",
    val filename: String = "",
    val ptt: Boolean = false,
    val timestampMs: Long = System.currentTimeMillis()
)

data class AppSettings(
    val autoStartOnBoot: Boolean = true,
    val collatorEnabled: Boolean = true,
    val maxMediaCacheMb: Int = 200
)
