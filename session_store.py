"""Per-sender session persistence mapping WhatsApp numbers to agy conversation IDs."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


class DedupeCache:
    """Bounded in-memory cache of recently processed message IDs."""

    def __init__(self, maxlen: int = 2048) -> None:
        self._seen: set[str] = set()
        self._order: deque[str] = deque()
        self._maxlen = maxlen

    def contains(self, msg_id: str) -> bool:
        return bool(msg_id and msg_id in self._seen)

    def add_if_new(self, msg_id: str) -> bool:
        if not msg_id:
            return True
        if msg_id in self._seen:
            return False
        if len(self._order) >= self._maxlen:
            oldest = self._order.popleft()
            self._seen.discard(oldest)
        self._seen.add(msg_id)
        self._order.append(msg_id)
        return True


class ContentDedupeCache:
    """Thread-safe TTL cache for cross-group message content deduplication."""

    def __init__(self, persist_path: Path | None = None, maxlen: int = 5000) -> None:
        self._persist_path = persist_path
        self._maxlen = maxlen
        self._lock = threading.Lock()
        self._entries: dict[str, float] = {}
        self._load()

    def _load(self) -> None:
        if not self._persist_path or not self._persist_path.exists():
            return
        try:
            raw = json.loads(self._persist_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        now = time.time()
        self._entries = {
            str(k): float(v) for k, v in raw.items() if isinstance(v, (int, float)) and float(v) > now
        }

    def _save_unlocked(self) -> None:
        if not self._persist_path:
            return
        try:
            self._persist_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._persist_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._entries), encoding="utf-8")
            tmp.replace(self._persist_path)
        except OSError:
            pass

    def _prune_unlocked(self, now: float) -> None:
        expired = [k for k, exp in self._entries.items() if exp <= now]
        for k in expired:
            del self._entries[k]
        if len(self._entries) > self._maxlen:
            oldest_keys = sorted(self._entries, key=self._entries.get)[: len(self._entries) - self._maxlen]
            for k in oldest_keys:
                del self._entries[k]

    def claim_if_new(self, key: str, ttl_seconds: float, *, now: float | None = None) -> bool:
        """Reserve `key` for `ttl_seconds` if unseen or expired; return True if newly claimed."""
        if not key or ttl_seconds <= 0:
            return True
        ts = time.time() if now is None else now
        with self._lock:
            self._prune_unlocked(ts)
            if self._entries.get(key, 0.0) > ts:
                return False
            self._entries[key] = ts + ttl_seconds
            if len(self._entries) > self._maxlen:
                self._prune_unlocked(ts)
            self._save_unlocked()
            return True

    def release(self, key: str) -> None:
        """Remove a previously claimed key (e.g., if forwarding failed)."""
        if not key:
            return
        with self._lock:
            if key in self._entries:
                del self._entries[key]
                self._save_unlocked()


@dataclass
class SenderSession:
    """Saved Antigravity session state for a single WhatsApp sender."""

    conversation_id: str | None = None
    mode: str | None = None
    model: str | None = None
    updated_at: str = ""


class SessionStore:
    """JSON-backed session store with per-sender asyncio locks."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._sessions: dict[str, SenderSession] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._io_lock = asyncio.Lock()
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for sender, data in raw.items():
                    if isinstance(data, dict):
                        self._sessions[sender] = SenderSession(
                            conversation_id=data.get("conversation_id"),
                            mode=data.get("mode"),
                            model=data.get("model"),
                            updated_at=data.get("updated_at", ""),
                        )
        except (OSError, json.JSONDecodeError):
            self._sessions = {}

    def _save_sync(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {sender: asdict(sess) for sender, sess in self._sessions.items()}
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self._path)

    def lock_for(self, sender: str) -> asyncio.Lock:
        """Return an asyncio lock dedicated to the given sender."""
        lock = self._locks.get(sender)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[sender] = lock
        return lock

    async def get(self, sender: str) -> SenderSession:
        """Return the current session for a sender (creating an empty one if absent)."""
        async with self._io_lock:
            return self._sessions.get(sender, SenderSession())

    async def update(
        self,
        sender: str,
        *,
        conversation_id: str | None = None,
        clear_conversation: bool = False,
        mode: str | None = None,
        model: str | None = None,
    ) -> SenderSession:
        """Update and persist fields on a sender's session."""
        async with self._io_lock:
            sess = self._sessions.get(sender, SenderSession())
            if clear_conversation:
                sess.conversation_id = None
            elif conversation_id is not None:
                sess.conversation_id = conversation_id
            if mode is not None:
                sess.mode = mode
            if model is not None:
                sess.model = model
            sess.updated_at = datetime.now(timezone.utc).isoformat()
            self._sessions[sender] = sess
            self._save_sync()
            return sess
