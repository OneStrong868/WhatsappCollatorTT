"""100% local WhatsApp-to-Antigravity bridge using Linked Devices (QR code via neonize)."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from pathlib import Path
from typing import Any

from neonize.client import NewClient
from neonize.events import ConnectedEv, MessageEv

from agy_runner import AgyRunner
from config import Settings, load_settings, normalize_phone
from session_store import DedupeCache, SessionStore
from whatsapp_client import split_message

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("local_whatsapp")

MAX_WHATSAPP_CHARS = 4096


def _unwrap_message(msg: Any, depth: int = 0) -> Any:
    """Unwrap ephemeral, view-once, device-sent, album-child, and edited message containers."""
    if msg is None or depth > 5:
        return msg
    for field in (
        "ephemeralMessage",
        "viewOnceMessage",
        "viewOnceMessageV2",
        "viewOnceMessageV2Extension",
        "documentWithCaptionMessage",
        "deviceSentMessage",
        "groupMentionedMessage",
        "associatedChildMessage",
        "botForwardedMessage",
        "botInvokeMessage",
        "spoilerMessage",
    ):
        if msg.HasField(field):
            inner = getattr(msg, field).message
            return _unwrap_message(inner, depth + 1)
    if msg.HasField("editedMessage"):
        inner = msg.editedMessage.message
        if inner.HasField("protocolMessage") and inner.protocolMessage.HasField("editedMessage"):
            return _unwrap_message(inner.protocolMessage.editedMessage, depth + 1)
        return _unwrap_message(inner, depth + 1)
    return msg


def extract_proto_text(proto_msg: Any, *, include_media_placeholders: bool = False) -> str:
    """Extract text or captions from a raw WhatsApp protobuf Message."""
    msg = _unwrap_message(proto_msg)
    if msg is None:
        return ""
    if msg.conversation:
        return msg.conversation.strip()
    if msg.HasField("extendedTextMessage") and msg.extendedTextMessage.text:
        return msg.extendedTextMessage.text.strip()
    if msg.HasField("imageMessage"):
        cap = msg.imageMessage.caption.strip()
        return f"[Image] {cap}".strip() if (cap or include_media_placeholders) else ""
    if msg.HasField("videoMessage"):
        cap = msg.videoMessage.caption.strip()
        return f"[Video] {cap}".strip() if (cap or include_media_placeholders) else ""
    if msg.HasField("ptvMessage"):
        cap = msg.ptvMessage.caption.strip()
        return f"[Video Note] {cap}".strip() if (cap or include_media_placeholders) else ""
    if msg.HasField("eventMessage"):
        ev_name = msg.eventMessage.name.strip()
        return f"[Event] {ev_name}".strip() if ev_name else "[Event]"
    if msg.HasField("groupInviteMessage"):
        g_name = msg.groupInviteMessage.groupName.strip()
        return f"[Group Invite] {g_name}".strip() if g_name else "[Group Invite]"
    if msg.HasField("newsletterAdminInviteMessage"):
        n_name = msg.newsletterAdminInviteMessage.newsletterName.strip()
        return f"[Channel Invite] {n_name}".strip() if n_name else "[Channel Invite]"
    if msg.HasField("buttonsMessage") and msg.buttonsMessage.contentText:
        return msg.buttonsMessage.contentText.strip()
    if msg.HasField("listMessage"):
        desc = msg.listMessage.description.strip() or msg.listMessage.title.strip()
        if desc:
            return desc
    if msg.HasField("templateMessage") and msg.templateMessage.HasField("hydratedTemplate"):
        ht = msg.templateMessage.hydratedTemplate
        txt = ht.hydratedContentText.strip() or ht.hydratedTitleText.strip()
        if txt:
            return txt
    if msg.HasField("interactiveMessage"):
        im = msg.interactiveMessage
        txt = im.body.text.strip() or im.header.title.strip()
        if txt:
            return txt
    if msg.HasField("productMessage"):
        title = msg.productMessage.product.title.strip()
        return f"[Product] {title}".strip() if title else "[Product]"
    if msg.HasField("documentMessage"):
        cap = msg.documentMessage.caption.strip()
        fname = msg.documentMessage.fileName.strip()
        if cap or include_media_placeholders:
            label = f"[Document: {fname}]" if fname else "[Document]"
            return f"{label} {cap}".strip()
        return ""
    if include_media_placeholders:
        if msg.HasField("audioMessage"):
            return "[Voice Note]" if getattr(msg.audioMessage, "PTT", False) else "[Audio]"
        if msg.HasField("stickerMessage") or msg.HasField("lottieStickerMessage"):
            return "[Sticker]"
        if msg.HasField("locationMessage") or msg.HasField("liveLocationMessage"):
            return "[Location]"
        if msg.HasField("contactMessage") or msg.HasField("contactsArrayMessage"):
            return "[Contact]"
        if msg.HasField("pollCreationMessage") or msg.HasField("pollCreationMessageV2") or msg.HasField("pollCreationMessageV3"):
            return "[Poll]"
        if msg.HasField("albumMessage"):
            return "[Album]"
    return ""


def extract_neonize_text(event: MessageEv, *, include_media_placeholders: bool = False) -> str:
    """Extract text or captions (including ephemeral/media messages) from a neonize `MessageEv`."""
    return extract_proto_text(event.Message, include_media_placeholders=include_media_placeholders)


def extract_neonize_media_info(event: MessageEv) -> dict[str, Any] | None:
    """Return metadata for downloadable image, video, audio, or document messages."""
    msg = _unwrap_message(event.Message)
    if msg is None:
        return None
    if msg.HasField("imageMessage"):
        mime = getattr(msg.imageMessage, "mimetype", "") or "image/jpeg"
        return {
            "kind": "image",
            "caption": msg.imageMessage.caption.strip(),
            "mimetype": mime,
            "thumbnail": getattr(msg.imageMessage, "JPEGThumbnail", b"") or b"",
            "ext": ".png" if "png" in mime else ".webp" if "webp" in mime else ".jpg",
            "unwrapped": msg,
        }
    if msg.HasField("videoMessage"):
        mime = getattr(msg.videoMessage, "mimetype", "") or "video/mp4"
        return {
            "kind": "video",
            "caption": msg.videoMessage.caption.strip(),
            "mimetype": mime,
            "seconds": int(getattr(msg.videoMessage, "seconds", 0) or 0),
            "gif_playback": bool(getattr(msg.videoMessage, "gifPlayback", False)),
            "thumbnail": getattr(msg.videoMessage, "JPEGThumbnail", b"") or b"",
            "ext": ".mp4",
            "unwrapped": msg,
        }
    if msg.HasField("ptvMessage"):
        mime = getattr(msg.ptvMessage, "mimetype", "") or "video/mp4"
        return {
            "kind": "video",
            "caption": msg.ptvMessage.caption.strip(),
            "mimetype": mime,
            "seconds": int(getattr(msg.ptvMessage, "seconds", 0) or 0),
            "gif_playback": bool(getattr(msg.ptvMessage, "gifPlayback", False)),
            "thumbnail": getattr(msg.ptvMessage, "JPEGThumbnail", b"") or b"",
            "ext": ".mp4",
            "unwrapped": msg,
        }
    if msg.HasField("audioMessage"):
        mime = getattr(msg.audioMessage, "mimetype", "") or "audio/ogg; codecs=opus"
        return {
            "kind": "audio",
            "ptt": bool(getattr(msg.audioMessage, "PTT", False)),
            "seconds": int(getattr(msg.audioMessage, "seconds", 0) or 0),
            "caption": "",
            "mimetype": mime,
            "ext": ".mp3" if "mpeg" in mime or "mp3" in mime else ".ogg",
            "unwrapped": msg,
        }
    if msg.HasField("documentMessage"):
        fname = msg.documentMessage.fileName.strip() or "document"
        mime = getattr(msg.documentMessage, "mimetype", "") or "application/octet-stream"
        ext = Path(fname).suffix or ".bin"
        return {
            "kind": "document",
            "caption": msg.documentMessage.caption.strip(),
            "filename": fname,
            "mimetype": mime,
            "ext": ext,
            "unwrapped": msg,
        }
    return None


def should_process_local_message(
    *,
    is_group: bool,
    is_from_me: bool,
    chat_user: str,
    sender_user: str,
    allow_self_chat: bool,
    allowed_senders: frozenset[str],
) -> bool:
    """Determine whether an incoming local WhatsApp message should be handled."""
    if is_group:
        return False

    if is_from_me:
        if not allow_self_chat or not chat_user or chat_user != sender_user:
            return False

    if allowed_senders and sender_user not in allowed_senders:
        return False

    return bool(chat_user)


class LocalWhatsAppBridge:
    """Connects a personal WhatsApp account (Linked Devices) directly to `agy`."""

    def __init__(
        self,
        settings: Settings,
        db_path: Path | None = None,
        allow_self_chat: bool = True,
    ) -> None:
        self.settings = settings
        self.db_path = db_path or Path(os.getenv("LOCAL_WA_DB_PATH", "whatsapp_local.sqlite3"))
        self.allow_self_chat = allow_self_chat
        self.store = SessionStore(settings.session_db_path)
        self.runner = AgyRunner(settings, self.store)
        self.seen_ids = DedupeCache(maxlen=1024)
        self.sent_ids = DedupeCache(maxlen=1024)

        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self._run_loop, daemon=True)
        self._loop_thread.start()

        self.client = NewClient(str(self.db_path))
        self._register_handlers()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _register_handlers(self) -> None:
        @self.client.event(ConnectedEv)
        def on_connected(_client: NewClient, _event: ConnectedEv) -> None:
            logger.info("Connected to WhatsApp! Message yourself (or DM this account) to chat with Antigravity.")

        @self.client.event(MessageEv)
        def on_message(client: NewClient, event: MessageEv) -> None:
            msg_id = event.Info.ID
            if not self.seen_ids.add_if_new(msg_id):
                return
            # Skip messages sent by this bridge itself (critical for self-chat).
            if self.sent_ids.contains(msg_id):
                return

            src = event.Info.MessageSource
            chat_user = normalize_phone(src.Chat.User)
            sender_user = normalize_phone(src.Sender.User)

            if not should_process_local_message(
                is_group=src.IsGroup,
                is_from_me=src.IsFromMe,
                chat_user=chat_user,
                sender_user=sender_user,
                allow_self_chat=self.allow_self_chat,
                allowed_senders=self.settings.allowed_senders,
            ):
                return

            text = extract_neonize_text(event)
            if not text:
                return

            logger.info("Received local WhatsApp message from %s", chat_user)
            asyncio.run_coroutine_threadsafe(
                self._handle_and_reply(client, src.Chat, chat_user, text),
                self._loop,
            )

    async def _handle_and_reply(
        self,
        client: NewClient,
        chat_jid: Any,
        chat_user: str,
        text: str,
    ) -> None:
        try:
            result = await self.runner.handle_message(chat_user, text)
            for chunk in split_message(result.reply, MAX_WHATSAPP_CHARS):
                resp = await asyncio.to_thread(client.send_message, chat_jid, chunk)
                if getattr(resp, "ID", ""):
                    self.sent_ids.add_if_new(resp.ID)
        except Exception:
            logger.exception("Failed handling local WhatsApp message from %s", chat_user)

    def start(self) -> None:
        """Connect to WhatsApp (prints QR code on first run) and block."""
        logger.info("Starting 100% local WhatsApp bridge (DB: %s)", self.db_path)
        logger.info("If prompted, scan the QR code in WhatsApp -> Settings -> Linked Devices.")
        self.client.connect()


def main() -> None:
    cfg = load_settings()
    allow_self = os.getenv("LOCAL_ALLOW_SELF_CHAT", "true").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    bridge = LocalWhatsAppBridge(cfg, allow_self_chat=allow_self)
    bridge.start()


if __name__ == "__main__":
    main()
