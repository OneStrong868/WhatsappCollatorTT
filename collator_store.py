"""Persistence layer for WhatsApp group lists and auto-collator trigger rules."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

ActionType = Literal["forward", "digest", "agy_reply", "react_emoji", "log_file"]

ACTION_DESCRIPTIONS: dict[ActionType, str] = {
    "forward": "Forward each new message immediately to receiver(s)",
    "digest": "Collate messages and forward a periodic batch digest",
    "agy_reply": "Run message through Antigravity (agy) and forward AI output",
    "react_emoji": "Send an emoji reaction on the triggering message",
    "log_file": "Append triggering messages to a local JSONL log file",
}


@dataclass
class ChatTarget:
    """A WhatsApp chat (group, contact, or self-chat) identified by JID string."""

    jid: str
    name: str


@dataclass
class GroupList:
    """A named user-curated list of WhatsApp groups."""

    name: str
    groups: list[ChatTarget] = field(default_factory=list)


@dataclass
class RuleAction:
    """An action executed when a message arrives in a watched group list."""

    action_type: ActionType
    receivers: list[ChatTarget] = field(default_factory=list)
    emoji: str = "👍"
    batch_minutes: int = 15
    agy_prompt_prefix: str = "Summarize or respond concisely to this WhatsApp group message:"
    log_path: str = "collated_messages.jsonl"


@dataclass
class CollatorRule:
    """Binds a named GroupList to one or more RuleActions."""

    id: str
    list_name: str
    actions: list[RuleAction] = field(default_factory=list)
    enabled: bool = True
    dedupe_enabled: bool = True
    dedupe_window_minutes: int = 120


class CollatorStore:
    """JSON-backed manager for group lists and collator rules."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.lists: dict[str, GroupList] = {}
        self.rules: list[CollatorRule] = []
        self._load()

    @property
    def is_configured(self) -> bool:
        return bool(self.lists and self.rules)

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return

        for name, ldata in raw.get("lists", {}).items():
            groups = [ChatTarget(**g) for g in ldata.get("groups", []) if isinstance(g, dict)]
            self.lists[name] = GroupList(name=name, groups=groups)

        for rdata in raw.get("rules", []):
            actions = []
            for adata in rdata.get("actions", []):
                receivers = [ChatTarget(**r) for r in adata.get("receivers", []) if isinstance(r, dict)]
                actions.append(
                    RuleAction(
                        action_type=adata["action_type"],
                        receivers=receivers,
                        emoji=adata.get("emoji", "👍"),
                        batch_minutes=int(adata.get("batch_minutes", 15)),
                        agy_prompt_prefix=adata.get(
                            "agy_prompt_prefix",
                            "Summarize or respond concisely to this WhatsApp group message:",
                        ),
                        log_path=adata.get("log_path", "collated_messages.jsonl"),
                    )
                )
            self.rules.append(
                CollatorRule(
                    id=rdata.get("id", str(uuid.uuid4())[:8]),
                    list_name=rdata["list_name"],
                    actions=actions,
                    enabled=bool(rdata.get("enabled", True)),
                    dedupe_enabled=bool(rdata.get("dedupe_enabled", True)),
                    dedupe_window_minutes=max(0, int(rdata.get("dedupe_window_minutes", 120))),
                )
            )

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "lists": {
                name: {"name": gl.name, "groups": [asdict(g) for g in gl.groups]}
                for name, gl in self.lists.items()
            },
            "rules": [
                {
                    "id": r.id,
                    "list_name": r.list_name,
                    "enabled": r.enabled,
                    "dedupe_enabled": r.dedupe_enabled,
                    "dedupe_window_minutes": r.dedupe_window_minutes,
                    "actions": [
                        {
                            "action_type": a.action_type,
                            "receivers": [asdict(rec) for rec in a.receivers],
                            "emoji": a.emoji,
                            "batch_minutes": a.batch_minutes,
                            "agy_prompt_prefix": a.agy_prompt_prefix,
                            "log_path": a.log_path,
                        }
                        for a in r.actions
                    ],
                }
                for r in self.rules
            ],
        }
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self._path)

    def create_list(self, name: str) -> GroupList:
        clean = name.strip()
        if not clean:
            raise ValueError("List name cannot be empty.")
        if clean not in self.lists:
            self.lists[clean] = GroupList(name=clean)
            self.save()
        return self.lists[clean]

    def add_group_to_list(self, list_name: str, group: ChatTarget) -> GroupList:
        gl = self.create_list(list_name)
        if not any(existing.jid == group.jid for existing in gl.groups):
            gl.groups.append(group)
            self.save()
        return gl

    def set_list_groups(self, list_name: str, groups: list[ChatTarget]) -> GroupList:
        """Replace all groups in `list_name` (deduplicated by JID) and save."""
        gl = self.create_list(list_name)
        deduped: list[ChatTarget] = []
        seen: set[str] = set()
        for g in groups:
            if g.jid not in seen:
                seen.add(g.jid)
                deduped.append(g)
        gl.groups = deduped
        self.save()
        return gl

    def remove_group_from_list(self, list_name: str, group_jid: str) -> bool:
        gl = self.lists.get(list_name)
        if not gl:
            return False
        before = len(gl.groups)
        gl.groups = [g for g in gl.groups if g.jid != group_jid]
        if len(gl.groups) != before:
            self.save()
            return True
        return False

    def delete_list(self, list_name: str) -> bool:
        if list_name not in self.lists:
            return False
        del self.lists[list_name]
        self.rules = [r for r in self.rules if r.list_name != list_name]
        self.save()
        return True

    def add_rule(
        self,
        list_name: str,
        actions: list[RuleAction],
        *,
        dedupe_enabled: bool = True,
        dedupe_window_minutes: int = 120,
    ) -> CollatorRule:
        if list_name not in self.lists:
            raise KeyError(f"Unknown group list: {list_name}")
        rule = CollatorRule(
            id=str(uuid.uuid4())[:8],
            list_name=list_name,
            actions=actions,
            enabled=True,
            dedupe_enabled=dedupe_enabled,
            dedupe_window_minutes=max(0, int(dedupe_window_minutes)),
        )
        self.rules.append(rule)
        self.save()
        return rule

    def get_matching_rules(self, group_jid: str) -> list[tuple[GroupList, CollatorRule]]:
        matches: list[tuple[GroupList, CollatorRule]] = []
        for rule in self.rules:
            if not rule.enabled:
                continue
            gl = self.lists.get(rule.list_name)
            if gl and any(g.jid == group_jid for g in gl.groups):
                matches.append((gl, rule))
        return matches
