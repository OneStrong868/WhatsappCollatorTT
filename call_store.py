"""Persistence and policy logic for WhatsApp incoming call handling."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Any

BUILTIN_CALL_REPLIES: list[str] = [
    "Sorry, I can't take calls right now. Please send me a text message.",
    "I'm currently in a meeting. I'll get back to you shortly via text.",
    "Driving at the moment — please send a text if it's urgent!",
    "This WhatsApp is connected to an automated assistant. Please send a text message instead.",
]


@dataclass
class CallConfig:
    """User-configurable incoming call rules, replies, and missed-call forwarding."""

    auto_reject_enabled: bool = False
    auto_reject_scope: str = "all"  # "all" | "specific" | "except_allowed"
    specific_numbers: list[str] = field(default_factory=list)
    quiet_hours_enabled: bool = False
    quiet_start: str = "22:00"
    quiet_end: str = "07:00"

    auto_reply_enabled: bool = False
    reply_mode: str = "builtin"  # "builtin" | "custom"
    builtin_reply_index: int = 0
    custom_reply_text: str = ""
    custom_presets: list[str] = field(default_factory=list)

    forward_missed_enabled: bool = False
    forward_receivers: list[dict[str, str]] = field(default_factory=list)

    def resolve_reply_text(self) -> str:
        if self.reply_mode == "custom" and self.custom_reply_text.strip():
            return self.custom_reply_text.strip()
        idx = max(0, min(self.builtin_reply_index, len(BUILTIN_CALL_REPLIES) - 1))
        return BUILTIN_CALL_REPLIES[idx]


def _in_quiet_hours(now: datetime, start_str: str, end_str: str) -> bool:
    try:
        sh, sm = (int(x) for x in start_str.split(":"))
        eh, em = (int(x) for x in end_str.split(":"))
        start_t = time(sh, sm)
        end_t = time(eh, em)
    except ValueError:
        return True
    cur = now.time()
    if start_t <= end_t:
        return start_t <= cur <= end_t
    return cur >= start_t or cur <= end_t


class CallStore:
    """JSON-backed configuration and call history store."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.config = CallConfig()
        self.history: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        cfg = raw.get("config")
        if isinstance(cfg, dict):
            self.config = CallConfig(
                auto_reject_enabled=bool(cfg.get("auto_reject_enabled", False)),
                auto_reject_scope=str(cfg.get("auto_reject_scope", "all")),
                specific_numbers=list(cfg.get("specific_numbers", [])),
                quiet_hours_enabled=bool(cfg.get("quiet_hours_enabled", False)),
                quiet_start=str(cfg.get("quiet_start", "22:00")),
                quiet_end=str(cfg.get("quiet_end", "07:00")),
                auto_reply_enabled=bool(cfg.get("auto_reply_enabled", False)),
                reply_mode=str(cfg.get("reply_mode", "builtin")),
                builtin_reply_index=int(cfg.get("builtin_reply_index", 0)),
                custom_reply_text=str(cfg.get("custom_reply_text", "")),
                custom_presets=list(cfg.get("custom_presets", [])),
                forward_missed_enabled=bool(cfg.get("forward_missed_enabled", False)),
                forward_receivers=list(cfg.get("forward_receivers", [])),
            )
        hist = raw.get("history")
        if isinstance(hist, list):
            self.history = hist[:100]

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"config": asdict(self.config), "history": self.history[:100]}
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self._path)

    def update_config(self, data: dict[str, Any]) -> CallConfig:
        for key, val in data.items():
            if hasattr(self.config, key):
                setattr(self.config, key, val)
        self.save()
        return self.config

    def record_call(self, entry: dict[str, Any]) -> None:
        self.history.insert(0, entry)
        self.history = self.history[:100]
        self.save()

    def should_auto_reject(
        self,
        caller_digits: str,
        allowed_senders: frozenset[str],
        now: datetime | None = None,
    ) -> bool:
        if not self.config.auto_reject_enabled:
            return False
        if self.config.quiet_hours_enabled:
            cur = now or datetime.now()
            if not _in_quiet_hours(cur, self.config.quiet_start, self.config.quiet_end):
                return False
        scope = self.config.auto_reject_scope
        if scope == "specific":
            return caller_digits in set(self.config.specific_numbers)
        if scope == "except_allowed":
            return caller_digits not in allowed_senders
        return True
