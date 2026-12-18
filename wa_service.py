"""Unified WhatsApp service managing a single neonize client, SSE event bus, local bridge, and collator."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

import qrcode
from neonize.client import NewClient
from neonize.events import (
    CallOfferEv,
    CallTerminateEv,
    ConnectedEv,
    DisconnectedEv,
    HistorySyncEv,
    MessageEv,
    QREv,
)
from neonize.utils.jid import Jid2String, build_jid

from agy_runner import AgyRunner
from call_store import CallStore
from collator_store import ChatTarget, CollatorStore
from config import Settings, _parse_bool, normalize_phone
from export_group_links import collect_and_write_group_links
from group_collator import collect_existing_chats
from local_whatsapp import (
    MAX_WHATSAPP_CHARS,
    extract_neonize_media_info,
    extract_neonize_text,
    extract_proto_text,
    should_process_local_message,
)
from session_store import ContentDedupeCache, DedupeCache, SessionStore
from whatsapp_client import split_message

logger = logging.getLogger("wa_service")


def qr_to_data_url(code: str) -> str:
    """Render a QR code string to a base64 PNG data URL."""
    img = qrcode.make(code)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\ufeff]")


def _format_message_timestamp(raw_ts: int | float | None) -> str:
    """Format a WhatsApp message timestamp (seconds or milliseconds) in local time."""
    if raw_ts and raw_ts > 0:
        seconds = raw_ts / 1000.0 if raw_ts > 1e11 else float(raw_ts)
        dt = datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone()
    else:
        dt = datetime.now().astimezone()
    return dt.strftime("%Y-%m-%d %I:%M:%S %p")


def compute_message_fingerprint(
    text: str,
    media_bytes: bytes | None = None,
    media_info: dict[str, Any] | None = None,
) -> str | None:
    """Return a normalized content fingerprint for cross-group deduplication."""
    if media_bytes:
        digest = hashlib.sha256(media_bytes).hexdigest()
        kind = (media_info or {}).get("kind", "bin")
        return f"media:{kind}:{digest}"

    if media_info:
        unwrapped = media_info.get("unwrapped")
        if unwrapped is not None:
            for field in ("imageMessage", "videoMessage", "ptvMessage", "audioMessage", "documentMessage"):
                if unwrapped.HasField(field):
                    file_sha = getattr(getattr(unwrapped, field), "fileSHA256", b"")
                    if file_sha:
                        return f"media-sha:{hashlib.sha256(file_sha).hexdigest()}"

    cleaned = _ZERO_WIDTH_RE.sub("", text or "")
    normalized = re.sub(r"\s+", " ", cleaned.strip().lower())
    if len(normalized) < 10:
        return None
    return f"text:{hashlib.sha256(normalized.encode('utf-8')).hexdigest()}"


class EventBus:
    """Thread-safe async pub/sub event bus for Server-Sent Events (SSE)."""

    def __init__(self) -> None:
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()
        self._lock = threading.Lock()
        self.recent_activity: deque[dict[str, Any]] = deque(maxlen=50)
        self.recent_logs: deque[dict[str, Any]] = deque(maxlen=100)
        self.recent_group_messages: deque[dict[str, Any]] = deque(maxlen=300)

    def publish(self, event_type: str, data: dict[str, Any], *, timestamp: str | None = None) -> None:
        payload = {
            "type": event_type,
            "data": data,
            "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
        }
        if event_type == "activity":
            self.recent_activity.appendleft(payload)
        elif event_type == "log":
            self.recent_logs.appendleft(payload)
        elif event_type == "group_message":
            self.recent_group_messages.append(payload)

        with self._lock:
            subs = list(self._subscribers)
        for loop, queue in subs:
            if not loop.is_closed():
                loop.call_soon_threadsafe(queue.put_nowait, payload)

    async def subscribe(self, heartbeat_seconds: float = 15.0) -> AsyncIterator[dict[str, Any] | None]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        entry = (loop, queue)
        with self._lock:
            self._subscribers.add(entry)
        try:
            while True:
                try:
                    yield await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                except asyncio.TimeoutError:
                    yield None
        finally:
            with self._lock:
                self._subscribers.discard(entry)


class WhatsAppService:
    """Owns the single neonize client and coordinates bridge, collator, and link exports."""

    def __init__(
        self,
        settings: Settings,
        session_store: SessionStore,
        collator_store: CollatorStore,
        runner: AgyRunner,
        bus: EventBus,
        call_store: CallStore | None = None,
    ) -> None:
        self.settings = settings
        self.session_store = session_store
        self.collator_store = collator_store
        self.call_store = call_store or CallStore(Path("call_config.json"))
        self.runner = runner
        self.bus = bus

        self.db_path = Path(os.getenv("LOCAL_WA_DB_PATH", "whatsapp_local.sqlite3"))
        self.media_dir = Path(os.getenv("MEDIA_CACHE_DIR", "media_cache"))
        self.media_dir.mkdir(parents=True, exist_ok=True)
        max_mb = max(1, int(os.getenv("MEDIA_CACHE_MAX_MB", str(getattr(settings, "media_cache_max_mb", 200)))))
        self.media_cache_max_bytes = max_mb * 1024 * 1024
        self.direct_history_path = Path(os.getenv("DIRECT_HISTORY_PATH", "direct_messages.json"))
        self._direct_lock = threading.Lock()
        self.direct_history: dict[str, list[dict[str, Any]]] = self._load_direct_history()
        self.allow_self_chat = os.getenv("LOCAL_ALLOW_SELF_CHAT", "true").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        self.state: str = "disconnected"  # disconnected | connecting | qr_ready | connected
        self.last_qr_data_url: str | None = None
        self.last_error: str | None = None
        self.bridge_enabled: bool = _parse_bool(os.getenv("BRIDGE_ENABLED"), False)
        self.collator_enabled: bool = True
        self.include_forward_metadata: bool = False

        self.seen_ids = DedupeCache()
        self.sent_ids = DedupeCache()
        dedupe_path_env = os.getenv("FORWARD_DEDUPE_PATH", "forward_dedupe.json")
        self.forward_dedupe = ContentDedupeCache(persist_path=Path(dedupe_path_env) if dedupe_path_env else None)
        self.group_names: dict[str, str] = {}
        self.digest_buffers: dict[tuple[str, int], list[str]] = {}
        self.digest_last_flush: dict[tuple[str, int], float] = {}
        self.active_calls: dict[str, dict[str, Any]] = {}

        self._client: NewClient | None = None
        self._conn_thread: threading.Thread | None = None
        self._worker_loop = asyncio.new_event_loop()
        self._worker_thread = threading.Thread(target=self._run_worker_loop, daemon=True)
        self._worker_thread.start()
        asyncio.run_coroutine_threadsafe(self._digest_loop(), self._worker_loop)

    def _run_worker_loop(self) -> None:
        asyncio.set_event_loop(self._worker_loop)
        self._worker_loop.run_forever()

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "bridge_enabled": self.bridge_enabled,
            "collator_enabled": self.collator_enabled,
            "include_forward_metadata": self.include_forward_metadata,
            "has_qr": self.last_qr_data_url is not None and self.state == "qr_ready",
            "qr_data_url": self.last_qr_data_url if self.state == "qr_ready" else None,
            "last_error": self.last_error,
            "lists_count": len(self.collator_store.lists),
            "rules_count": len(self.collator_store.rules),
        }

    def _emit_status(self) -> None:
        self.bus.publish("status", self.status_snapshot())

    def _emit_log(self, level: str, message: str) -> None:
        self.bus.publish("log", {"level": level, "message": message})

    def connect(self) -> dict[str, Any]:
        """Start the neonize client in a background thread if not already running."""
        if self._conn_thread and self._conn_thread.is_alive() and self.state in {"connecting", "qr_ready", "connected"}:
            return self.status_snapshot()

        self.last_error = None
        self.state = "connecting"
        self._emit_status()
        self._emit_log("INFO", f"Starting local WhatsApp client ({self.db_path})...")

        client = NewClient(str(self.db_path))
        self._client = client
        self._register_handlers(client)

        def _run() -> None:
            try:
                client.connect()
            except Exception as exc:
                self.last_error = str(exc)
                self._emit_log("ERROR", f"WhatsApp connection error: {exc}")
            finally:
                if self._client is client:
                    self.state = "disconnected"
                    self._emit_status()

        self._conn_thread = threading.Thread(target=_run, daemon=True)
        self._conn_thread.start()
        return self.status_snapshot()

    def disconnect(self) -> dict[str, Any]:
        """Disconnect the active neonize client."""
        client = self._client
        thread = self._conn_thread
        self._client = None
        self._conn_thread = None
        if client is not None:
            for method_name in ("disconnect", "stop"):
                fn = getattr(client, method_name, None)
                if callable(fn):
                    try:
                        fn()
                    except Exception as exc:
                        logger.debug("%s error: %s", method_name, exc)
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self.state = "disconnected"
        self.last_qr_data_url = None
        self._emit_log("INFO", "Disconnected local WhatsApp client.")
        self._emit_status()
        return self.status_snapshot()

    def _register_handlers(self, client: NewClient) -> None:
        @client.event.qr
        def on_qr(_c: NewClient, qr_data: bytes) -> None:
            code = qr_data.decode("utf-8", errors="replace").strip()
            if code:
                self.last_qr_data_url = qr_to_data_url(code)
                self.state = "qr_ready"
                self._emit_log("INFO", "QR code ready — scan in WhatsApp -> Linked Devices.")
                self.bus.publish("qr", {"qr_data_url": self.last_qr_data_url})
                self._emit_status()

        @client.event(ConnectedEv)
        def on_connected(_c: NewClient, _ev: ConnectedEv) -> None:
            self.state = "connected"
            self.last_qr_data_url = None
            self.last_error = None
            self._emit_log("INFO", "WhatsApp connected!")
            self._emit_status()

        @client.event(DisconnectedEv)
        def on_disconnected(_c: NewClient, _ev: DisconnectedEv) -> None:
            self.state = "disconnected"
            self._emit_log("WARNING", "WhatsApp disconnected.")
            self._emit_status()

        @client.event(CallOfferEv)
        def on_call_offer(c: NewClient, event: CallOfferEv) -> None:
            meta = event.basicCallMeta
            call_from = getattr(meta, "from")
            call_id = meta.callID
            caller_jid = Jid2String(call_from)
            caller_digits = normalize_phone(call_from.User)
            caller_name = self._resolve_caller_name(c, call_from, caller_digits)
            call_info = {
                "call_id": call_id,
                "caller_jid": caller_jid,
                "caller_digits": caller_digits,
                "caller_name": caller_name,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": "ringing",
                "auto_handled": False,
            }
            self.active_calls[call_id] = call_info
            self._emit_log("INFO", f"Incoming WhatsApp call from {caller_name} (+{caller_digits})")
            self.bus.publish("call_offer", call_info)
            asyncio.run_coroutine_threadsafe(
                self._maybe_auto_handle_call(c, call_from, call_info),
                self._worker_loop,
            )

        @client.event(CallTerminateEv)
        def on_call_terminate(_c: NewClient, event: CallTerminateEv) -> None:
            meta = event.basicCallMeta
            call_id = meta.callID
            reason = event.reason or "terminated"
            info = self.active_calls.pop(call_id, None)
            self.bus.publish("call_terminate", {"call_id": call_id, "reason": reason})
            if info and not info.get("auto_handled"):
                info["status"] = f"missed ({reason})"
                self.call_store.record_call(info)
                if self.call_store.config.forward_missed_enabled:
                    asyncio.run_coroutine_threadsafe(
                        self._forward_call_alert(info, f"Missed Call ({reason})"),
                        self._worker_loop,
                    )

        @client.event(MessageEv)
        def on_message(c: NewClient, event: MessageEv) -> None:
            try:
                msg_id = event.Info.ID
                if not self.seen_ids.add_if_new(msg_id) or self.sent_ids.contains(msg_id):
                    return

                src = event.Info.MessageSource
                text = extract_neonize_text(event, include_media_placeholders=True)
                if not text:
                    return

                if src.IsGroup:
                    group_jid = Jid2String(src.Chat)
                    sender_name = event.Info.Pushname or f"+{src.Sender.User}"
                    media_info = extract_neonize_media_info(event)
                    asyncio.run_coroutine_threadsafe(
                        self._process_group_message(
                            c, event, msg_id, group_jid, sender_name, text, media_info
                        ),
                        self._worker_loop,
                    )
                else:
                    chat_jid = Jid2String(src.Chat)
                    sender_name = "Me" if src.IsFromMe else (event.Info.Pushname or f"+{src.Sender.User}")
                    self.record_direct_message(chat_jid, sender_name, text, src.IsFromMe)
                    self.bus.publish(
                        "direct_message",
                        {
                            "chat_jid": chat_jid,
                            "sender": sender_name,
                            "is_from_me": src.IsFromMe,
                            "text": text,
                        },
                    )
                    if not self.bridge_enabled:
                        return
                    chat_user = normalize_phone(src.Chat.User)
                    sender_user = normalize_phone(src.Sender.User)
                    if not should_process_local_message(
                        is_group=False,
                        is_from_me=src.IsFromMe,
                        chat_user=chat_user,
                        sender_user=sender_user,
                        allow_self_chat=self.allow_self_chat,
                        allowed_senders=self.settings.allowed_senders,
                    ):
                        return
                    asyncio.run_coroutine_threadsafe(
                        self._handle_local_bridge(c, src.Chat, chat_user, text),
                        self._worker_loop,
                    )
            except Exception as exc:
                logger.exception("Unhandled error in on_message: %s", exc)
                self._emit_log("ERROR", f"Message handler error: {exc}")

        @client.event(HistorySyncEv)
        def on_history_sync(c: NewClient, event: HistorySyncEv) -> None:
            try:
                added = self.process_history_sync(c, event)
                if added:
                    self._emit_log("INFO", f"Synced {added} missed message(s) from WhatsApp history.")
            except Exception as exc:
                logger.exception("Unhandled error in on_history_sync: %s", exc)
                self._emit_log("ERROR", f"History sync error: {exc}")

    def _require_connected(self) -> NewClient:
        if self._client is None or self.state != "connected":
            raise RuntimeError("WhatsApp is not connected yet. Connect and scan the QR code first.")
        return self._client

    def get_joined_groups(self) -> list[ChatTarget]:
        client = self._require_connected()
        groups = []
        for grp in client.get_joined_groups():
            jid_str = Jid2String(grp.JID)
            name = grp.GroupName.Name or jid_str
            self.group_names[jid_str] = name
            groups.append(ChatTarget(jid=jid_str, name=name))
        return groups

    def get_existing_chats(self) -> list[ChatTarget]:
        client = self._require_connected()
        return collect_existing_chats(client)

    def export_group_links(self, output_path: Path) -> tuple[int, int]:
        client = self._require_connected()
        exported, skipped = collect_and_write_group_links(client, output_path)
        self._emit_log("INFO", f"Exported {exported} group link(s) to {output_path} ({skipped} skipped).")
        return exported, skipped

    def send_direct_message(self, jid_str: str, text: str) -> None:
        """Send a WhatsApp text message synchronously (called via asyncio.to_thread)."""
        client = self._require_connected()
        user, _, server = jid_str.partition("@")
        target_jid = build_jid(user.partition(":")[0], server or "s.whatsapp.net")
        for chunk in split_message(text, MAX_WHATSAPP_CHARS):
            resp = client.send_message(target_jid, chunk)
            if getattr(resp, "ID", ""):
                self.sent_ids.add_if_new(resp.ID)
        canonical_jid = Jid2String(target_jid)
        self.record_direct_message(canonical_jid, "Me", text, True)
        self.bus.publish("activity", {"kind": "direct_send", "sender": jid_str, "text": text})

    def prune_media_cache(self, max_bytes: int | None = None) -> int:
        """Delete oldest cached media files when total size exceeds max_bytes."""
        limit = self.media_cache_max_bytes if max_bytes is None else max(0, max_bytes)
        if not self.media_dir.exists():
            return 0
        entries: list[tuple[float, int, Path]] = []
        total_size = 0
        for p in self.media_dir.iterdir():
            if not p.is_file():
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, p))
            total_size += st.st_size
        if total_size <= limit:
            return 0
        entries.sort(key=lambda item: item[0])
        removed = 0
        for _mtime, size, path in entries:
            if total_size <= limit:
                break
            try:
                path.unlink()
                total_size -= size
                removed += 1
            except OSError:
                pass
        if removed:
            self._emit_log("INFO", f"Pruned {removed} old cached media file(s) from {self.media_dir}.")
        return removed

    def _load_direct_history(self) -> dict[str, list[dict[str, Any]]]:
        if not self.direct_history_path.exists():
            return {}
        try:
            raw = json.loads(self.direct_history_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): list(v)[-200:] for k, v in raw.items() if isinstance(v, list)}
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def _save_direct_history(self) -> None:
        try:
            tmp = self.direct_history_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.direct_history, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.direct_history_path)
        except OSError as exc:
            logger.debug("Failed saving direct history: %s", exc)

    def record_direct_message(
        self,
        chat_jid: str,
        sender: str,
        text: str,
        is_from_me: bool,
        *,
        timestamp: str | None = None,
    ) -> None:
        if not chat_jid or not text:
            return
        entry = {
            "sender": sender,
            "text": text,
            "is_from_me": bool(is_from_me),
            "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
        }
        with self._direct_lock:
            hist = self.direct_history.setdefault(chat_jid, [])
            hist.append(entry)
            if len(hist) > 200:
                self.direct_history[chat_jid] = hist[-200:]
            self._save_direct_history()

    def get_direct_history(self, chat_jid: str) -> list[dict[str, Any]]:
        if chat_jid.endswith("@g.us"):
            return [
                {
                    "sender": m.get("data", {}).get("sender", ""),
                    "text": m.get("data", {}).get("text", ""),
                    "is_from_me": False,
                    "timestamp": m.get("timestamp", ""),
                }
                for m in self.bus.recent_group_messages
                if m.get("data", {}).get("group_jid") == chat_jid
            ]
        with self._direct_lock:
            return list(self.direct_history.get(chat_jid, []))

    def process_history_sync(self, client: NewClient | None, event: HistorySyncEv) -> int:
        """Populate missed group/direct messages from a WhatsApp HistorySyncEv."""
        added = 0
        data = getattr(event, "Data", None)
        if data is None:
            return 0
        for conv in getattr(data, "conversations", []):
            chat_jid = getattr(conv, "ID", "") or ""
            if not chat_jid or chat_jid == "status@broadcast":
                continue
            is_group = chat_jid.endswith("@g.us")
            group_name = getattr(conv, "name", "") or getattr(conv, "displayName", "") or ""
            if is_group:
                if group_name:
                    self.group_names[chat_jid] = group_name
                else:
                    group_name = self.group_names.get(chat_jid, chat_jid)

            items: list[tuple[int, str, str, str, bool]] = []
            for hs_msg in getattr(conv, "messages", []):
                wmi = getattr(hs_msg, "message", None)
                if wmi is None:
                    continue
                key = getattr(wmi, "key", None)
                msg_id = getattr(key, "ID", "") if key is not None else ""
                if not msg_id or not self.seen_ids.add_if_new(msg_id) or self.sent_ids.contains(msg_id):
                    continue
                proto_msg = getattr(wmi, "message", None)
                text = extract_proto_text(proto_msg, include_media_placeholders=is_group)
                if not text:
                    continue
                ts = int(getattr(wmi, "messageTimestamp", 0) or 0)
                is_from_me = bool(getattr(key, "fromMe", False)) if key is not None else False
                participant = getattr(key, "participant", "") if key is not None else ""
                sender_name = (
                    "Me"
                    if is_from_me
                    else (getattr(wmi, "pushName", "") or participant or ("Member" if is_group else chat_jid))
                )
                items.append((ts, msg_id, sender_name, text, is_from_me))

            items.sort(key=lambda it: it[0])
            for ts, msg_id, sender_name, text, is_from_me in items:
                iso_ts = (
                    datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
                    if ts > 0
                    else datetime.now(timezone.utc).isoformat()
                )
                if is_group:
                    self.bus.publish(
                        "group_message",
                        {
                            "msg_id": msg_id,
                            "group_jid": chat_jid,
                            "group_name": group_name,
                            "sender": sender_name,
                            "text": text,
                            "media_url": None,
                            "media_kind": None,
                        },
                        timestamp=iso_ts,
                    )
                else:
                    self.record_direct_message(chat_jid, sender_name, text, is_from_me, timestamp=iso_ts)
                added += 1
        return added

    def _resolve_caller_name(self, client: NewClient, call_from: Any, caller_digits: str) -> str:
        try:
            c = client.contact.get_contact(call_from)
            info = c.Info
            return info.FullName or info.FirstName or info.PushName or info.BusinessName or f"+{caller_digits}"
        except Exception:
            return f"+{caller_digits}"

    async def _forward_call_alert(self, call_info: dict[str, Any], label: str) -> None:
        if self._client is None or self.state != "connected":
            return
        msg = (
            f"[{label}] {call_info.get('caller_name', '')} "
            f"(+{call_info.get('caller_digits', '')}) at {call_info.get('timestamp', '')}"
        )
        for rec in self.call_store.config.forward_receivers:
            jid = rec.get("jid", "")
            if jid:
                try:
                    await self._send_text_to_jid_str(self._client, jid, msg)
                except Exception as exc:
                    self._emit_log("ERROR", f"Failed forwarding call alert to {jid}: {exc}")

    async def _maybe_auto_handle_call(
        self, client: NewClient, call_from: Any, call_info: dict[str, Any]
    ) -> None:
        caller_digits = call_info["caller_digits"]
        if not self.call_store.should_auto_reject(caller_digits, self.settings.allowed_senders):
            return

        call_info["auto_handled"] = True
        call_info["status"] = "auto_rejected"
        try:
            await asyncio.to_thread(client.reject_call, call_from, call_info["call_id"])
            self._emit_log("INFO", f"Auto-rejected call from +{caller_digits}")
        except Exception as exc:
            self._emit_log("ERROR", f"Auto-reject failed: {exc}")

        if self.call_store.config.auto_reply_enabled:
            reply_text = self.call_store.config.resolve_reply_text()
            try:
                await self._send_text_to_jid_str(client, call_info["caller_jid"], reply_text)
                call_info["reply_sent"] = reply_text
            except Exception as exc:
                self._emit_log("ERROR", f"Auto-reply failed: {exc}")

        self.call_store.record_call(call_info)
        if self.call_store.config.forward_missed_enabled:
            await self._forward_call_alert(call_info, "Auto-Rejected Call")
        self.bus.publish("call_terminate", {"call_id": call_info["call_id"], "reason": "auto_rejected"})

    async def handle_call_action(
        self,
        call_id: str,
        action: str,
        reply_text: str = "",
        forward_target: str = "",
    ) -> dict[str, Any]:
        """Execute an interactive call action from the web UI popup."""
        info = self.active_calls.get(call_id)
        if info is None:
            info = next((h for h in self.call_store.history if h.get("call_id") == call_id), None)
        if info is None:
            raise KeyError(f"Unknown call_id: {call_id}")

        if action == "dismiss":
            self.active_calls.pop(call_id, None)
            return {"ok": True, "action": "dismiss"}

        client = self._require_connected()
        user, _, server = info["caller_jid"].partition("@")
        call_from = build_jid(user.partition(":")[0], server or "s.whatsapp.net")

        if action in {"reject", "reject_and_reply"}:
            info["auto_handled"] = True
            info["status"] = "rejected_by_user"
            await asyncio.to_thread(client.reject_call, call_from, call_id)
            self.active_calls.pop(call_id, None)

        if action in {"reject_and_reply", "reply_only"}:
            text = reply_text.strip() or self.call_store.config.resolve_reply_text()
            await self._send_text_to_jid_str(client, info["caller_jid"], text)
            info["reply_sent"] = text

        if action == "forward_alert":
            if forward_target.strip():
                msg = f"[Forwarded Call Alert] {info['caller_name']} (+{info['caller_digits']})"
                await self._send_text_to_jid_str(client, forward_target.strip(), msg)
            else:
                await self._forward_call_alert(info, "Call Alert")

        self.call_store.record_call(info)
        return {"ok": True, "action": action, "call": info}

    async def _send_text(self, client: NewClient, target_jid: Any, text: str) -> None:
        for chunk in split_message(text, MAX_WHATSAPP_CHARS):
            resp = await asyncio.to_thread(client.send_message, target_jid, chunk)
            if getattr(resp, "ID", ""):
                self.sent_ids.add_if_new(resp.ID)

    async def _send_text_to_jid_str(self, client: NewClient, jid_str: str, text: str) -> None:
        user, _, server = jid_str.partition("@")
        target_jid = build_jid(user.partition(":")[0], server or "s.whatsapp.net")
        await self._send_text(client, target_jid, text)

    async def _handle_local_bridge(
        self, client: NewClient, chat_jid: Any, chat_user: str, text: str
    ) -> None:
        self.bus.publish("activity", {"kind": "bridge_in", "sender": chat_user, "text": text})
        try:
            res = await self.runner.handle_message(chat_user, text)
            await self._send_text(client, chat_jid, res.reply)
            self.bus.publish("activity", {"kind": "bridge_out", "sender": chat_user, "text": res.reply})
        except Exception as exc:
            self._emit_log("ERROR", f"Bridge error for {chat_user}: {exc}")

    def _resolve_group_name(self, client: NewClient, chat_jid: Any, group_jid: str) -> str:
        if group_jid in self.group_names:
            return self.group_names[group_jid]
        for gl in self.collator_store.lists.values():
            for g in gl.groups:
                if g.jid == group_jid:
                    self.group_names[group_jid] = g.name
                    return g.name
        try:
            info = client.get_group_info(chat_jid)
            if info.GroupName.Name:
                self.group_names[group_jid] = info.GroupName.Name
                return info.GroupName.Name
        except Exception:
            pass
        return group_jid

    async def _send_media_to_jid_str(
        self,
        client: NewClient,
        jid_str: str,
        media_bytes: bytes,
        media_info: dict[str, Any],
        header_caption: str,
    ) -> None:
        from neonize.proto.waE2E.WAWebProtobufsE2E_pb2 import (
            AudioMessage,
            DocumentMessage,
            ImageMessage,
            Message,
            VideoMessage,
        )
        from neonize.utils.enum import MediaType

        user, _, server = jid_str.partition("@")
        target_jid = build_jid(user.partition(":")[0], server or "s.whatsapp.net")
        kind = media_info["kind"]
        caption_val = header_caption or None
        resp = None

        if kind == "image":
            upload = await asyncio.to_thread(client.upload, media_bytes, MediaType.MediaImage)
            msg = Message(
                imageMessage=ImageMessage(
                    URL=upload.url,
                    caption=caption_val,
                    directPath=upload.DirectPath,
                    fileEncSHA256=upload.FileEncSHA256,
                    fileLength=upload.FileLength,
                    fileSHA256=upload.FileSHA256,
                    mediaKey=upload.MediaKey,
                    mimetype=media_info.get("mimetype", "image/jpeg"),
                    JPEGThumbnail=media_info.get("thumbnail") or b"",
                )
            )
            resp = await asyncio.to_thread(client.send_message, target_jid, msg)
        elif kind == "video":
            upload = await asyncio.to_thread(client.upload, media_bytes, MediaType.MediaVideo)
            msg = Message(
                videoMessage=VideoMessage(
                    URL=upload.url,
                    caption=caption_val,
                    seconds=int(media_info.get("seconds", 0)),
                    gifPlayback=bool(media_info.get("gif_playback", False)),
                    directPath=upload.DirectPath,
                    fileEncSHA256=upload.FileEncSHA256,
                    fileLength=upload.FileLength,
                    fileSHA256=upload.FileSHA256,
                    mediaKey=upload.MediaKey,
                    mimetype=media_info.get("mimetype", "video/mp4"),
                    JPEGThumbnail=media_info.get("thumbnail") or b"",
                )
            )
            resp = await asyncio.to_thread(client.send_message, target_jid, msg)
        elif kind == "audio":
            if header_caption:
                await self._send_text(client, target_jid, header_caption)
            upload = await asyncio.to_thread(client.upload, media_bytes, MediaType.MediaAudio)
            audio_msg = Message(
                audioMessage=AudioMessage(
                    URL=upload.url,
                    seconds=int(media_info.get("seconds", 0)),
                    directPath=upload.DirectPath,
                    fileEncSHA256=upload.FileEncSHA256,
                    fileLength=upload.FileLength,
                    fileSHA256=upload.FileSHA256,
                    mediaKey=upload.MediaKey,
                    mimetype=media_info.get("mimetype", "audio/ogg; codecs=opus"),
                    PTT=bool(media_info.get("ptt", False)),
                )
            )
            resp = await asyncio.to_thread(client.send_message, target_jid, audio_msg)
        elif kind == "document":
            upload = await asyncio.to_thread(client.upload, media_bytes, MediaType.MediaDocument)
            doc_msg = Message(
                documentMessage=DocumentMessage(
                    URL=upload.url,
                    caption=caption_val,
                    fileName=media_info.get("filename") or "document",
                    directPath=upload.DirectPath,
                    fileEncSHA256=upload.FileEncSHA256,
                    fileLength=upload.FileLength,
                    fileSHA256=upload.FileSHA256,
                    mediaKey=upload.MediaKey,
                    mimetype=media_info.get("mimetype", "application/octet-stream"),
                )
            )
            resp = await asyncio.to_thread(client.send_message, target_jid, doc_msg)
        if resp is not None and getattr(resp, "ID", ""):
            self.sent_ids.add_if_new(resp.ID)

    async def _process_group_message(
        self,
        client: NewClient,
        event: MessageEv,
        msg_id: str,
        group_jid: str,
        sender_name: str,
        text: str,
        media_info: dict[str, Any] | None,
    ) -> None:
        src = event.Info.MessageSource
        group_name = await asyncio.to_thread(self._resolve_group_name, client, src.Chat, group_jid)
        logger.info("Group msg [%s] %s: %s", group_name, sender_name, text[:80])

        media_bytes: bytes | None = None
        media_url: str | None = None
        media_kind: str | None = None

        if media_info is not None:
            media_kind = media_info["kind"]
            for dl_target in (media_info["unwrapped"], event.Message):
                if dl_target is None:
                    continue
                try:
                    media_bytes = await asyncio.wait_for(
                        asyncio.to_thread(client.download_any, dl_target),
                        timeout=30.0,
                    )
                    if media_bytes:
                        break
                except Exception as exc:
                    self._emit_log("WARNING", f"Failed downloading {media_kind} media: {exc}")
            if media_bytes:
                safe_id = "".join(ch for ch in msg_id if ch.isalnum() or ch in "-_") or "media"
                fname = f"{safe_id}{media_info.get('ext', '.bin')}"
                (self.media_dir / fname).write_bytes(media_bytes)
                self.prune_media_cache()
                media_url = f"/api/media/{fname}"
            else:
                self._emit_log("WARNING", f"No media bytes downloaded for {media_kind} ({msg_id}); cannot forward media file.")

        self.bus.publish(
            "group_message",
            {
                "msg_id": msg_id,
                "group_jid": group_jid,
                "group_name": group_name,
                "sender": sender_name,
                "text": text,
                "media_url": media_url,
                "media_kind": media_kind,
            },
        )

        if not self.collator_enabled:
            return
        matches = self.collator_store.get_matching_rules(group_jid)
        if not matches:
            return
        await self._execute_collator_matches(
            client,
            event,
            group_jid,
            group_name,
            sender_name,
            text,
            matches,
            media_bytes=media_bytes,
            media_info=media_info,
        )

    async def _execute_collator_matches(
        self,
        client: NewClient,
        event: MessageEv,
        group_jid: str,
        group_name: str,
        sender_name: str,
        text: str,
        matches: list[tuple[Any, Any]],
        *,
        media_bytes: bytes | None = None,
        media_info: dict[str, Any] | None = None,
    ) -> None:
        src = event.Info.MessageSource
        ts_label = _format_message_timestamp(getattr(event.Info, "Timestamp", 0))
        formatted = f"[{group_name}] ({ts_label})\n{sender_name}:\n\n{text}"
        forward_text = formatted if self.include_forward_metadata else text
        fp = compute_message_fingerprint(text, media_bytes, media_info)
        self.bus.publish(
            "activity",
            {"kind": "collator_trigger", "group": group_name, "sender": sender_name, "text": text},
        )

        for gl, rule in matches:
            dedupe_ttl = max(0, int(getattr(rule, "dedupe_window_minutes", 120))) * 60
            dedupe_on = bool(getattr(rule, "dedupe_enabled", True)) and dedupe_ttl > 0 and fp is not None
            for idx, action in enumerate(rule.actions):
                try:
                    if action.action_type == "forward":
                        for rec in action.receivers:
                            dedupe_key = f"{rec.jid}:{fp}" if dedupe_on else ""
                            if dedupe_key and not self.forward_dedupe.claim_if_new(dedupe_key, dedupe_ttl):
                                logger.info("Skipped duplicate [%s] -> %s", group_name, rec.jid)
                                continue
                            try:
                                if media_info is not None:
                                    if not media_bytes:
                                        if dedupe_key:
                                            self.forward_dedupe.release(dedupe_key)
                                        self._emit_log(
                                            "WARNING",
                                            f"Skipped forwarding {media_info['kind']} from [{group_name}] (download failed).",
                                        )
                                        continue
                                    cap = media_info.get("caption") or ""
                                    if self.include_forward_metadata:
                                        media_caption = f"[{group_name}] ({ts_label})\n{sender_name}" + (
                                            f":\n\n{cap}" if cap else ""
                                        )
                                    else:
                                        media_caption = cap
                                    await self._send_media_to_jid_str(
                                        client, rec.jid, media_bytes, media_info, media_caption
                                    )
                                    logger.info("Forwarded [%s] (%s) -> %s", group_name, media_info["kind"], rec.jid)
                                else:
                                    await self._send_text_to_jid_str(client, rec.jid, forward_text)
                                    logger.info("Forwarded [%s] (text) -> %s", group_name, rec.jid)
                            except Exception:
                                if dedupe_key:
                                    self.forward_dedupe.release(dedupe_key)
                                raise
                    elif action.action_type == "digest":
                        digest_key = f"digest:{rule.id}:{idx}:{fp}" if dedupe_on else ""
                        if digest_key and not self.forward_dedupe.claim_if_new(digest_key, dedupe_ttl):
                            logger.info("Skipped duplicate digest item [%s]", group_name)
                            continue
                        key = (rule.id, idx)
                        self.digest_buffers.setdefault(key, []).append(forward_text)
                        self.digest_last_flush.setdefault(key, time.monotonic())
                    elif action.action_type == "agy_reply":
                        prompt = f"{action.agy_prompt_prefix}\n\n{formatted}"
                        res = await self.runner.handle_message(f"collator-{rule.id}", prompt)
                        out = f"[{group_name} -> Antigravity]\n{res.reply}"
                        for rec in action.receivers:
                            await self._send_text_to_jid_str(client, rec.jid, out)
                    elif action.action_type == "react_emoji":
                        reaction = client.build_reaction(src.Chat, src.Sender, event.Info.ID, action.emoji)
                        resp = await asyncio.to_thread(client.send_message, src.Chat, reaction)
                        if getattr(resp, "ID", ""):
                            self.sent_ids.add_if_new(resp.ID)
                    elif action.action_type == "log_file":
                        entry = {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "list": gl.name,
                            "group": group_name,
                            "group_jid": group_jid,
                            "sender": sender_name,
                            "text": text,
                        }
                        with Path(action.log_path).open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                except Exception as exc:
                    self._emit_log("ERROR", f"Collator action '{action.action_type}' failed: {exc}")

    async def _digest_loop(self) -> None:
        while True:
            await asyncio.sleep(30)
            if not self.collator_enabled or self._client is None or self.state != "connected":
                continue
            now = time.monotonic()
            for rule in self.collator_store.rules:
                if not rule.enabled:
                    continue
                for idx, action in enumerate(rule.actions):
                    if action.action_type != "digest":
                        continue
                    key = (rule.id, idx)
                    buf = self.digest_buffers.get(key)
                    if not buf:
                        continue
                    last = self.digest_last_flush.get(key, now)
                    if now - last >= action.batch_minutes * 60:
                        batch = "\n\n".join(buf)
                        self.digest_buffers[key] = []
                        self.digest_last_flush[key] = now
                        header = f"=== Collated Digest ({rule.list_name}, {len(buf)} msg) ===\n"
                        for rec in action.receivers:
                            try:
                                await self._send_text_to_jid_str(self._client, rec.jid, header + batch)
                            except Exception as exc:
                                self._emit_log("ERROR", f"Digest flush failed for {rec.jid}: {exc}")
