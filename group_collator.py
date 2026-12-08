"""Interactive WhatsApp group list manager and real-time auto-collator."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from neonize.client import NewClient
from neonize.events import ConnectedEv, MessageEv
from neonize.utils.jid import Jid2String, build_jid

from agy_runner import AgyRunner
from collator_store import (
    ACTION_DESCRIPTIONS,
    ActionType,
    ChatTarget,
    CollatorStore,
    RuleAction,
)
from config import Settings, load_settings, normalize_phone
from local_whatsapp import MAX_WHATSAPP_CHARS, extract_neonize_text
from session_store import DedupeCache, SessionStore
from whatsapp_client import split_message

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("group_collator")

ACTION_ORDER: list[ActionType] = ["forward", "digest", "agy_reply", "react_emoji", "log_file"]


def parse_receiver_input(raw: str) -> ChatTarget | None:
    """Parse a manually entered phone number or JID string into a ChatTarget."""
    cleaned = raw.strip()
    if not cleaned:
        return None
    if "@" in cleaned:
        return ChatTarget(jid=cleaned, name=cleaned)
    digits = normalize_phone(cleaned)
    if not digits:
        return None
    jid = Jid2String(build_jid(digits))
    return ChatTarget(jid=jid, name=f"+{digits}")


def collect_existing_chats(client: NewClient) -> list[ChatTarget]:
    """Gather all known chats: self-chat, joined groups, and saved contacts."""
    chats: list[ChatTarget] = []
    seen_jids: set[str] = set()

    try:
        me = client.get_me()
        if getattr(me, "JID", None) and me.JID.User:
            me_jid = Jid2String(build_jid(me.JID.User))
            seen_jids.add(me_jid)
            chats.append(ChatTarget(jid=me_jid, name=f"Message Yourself (+{me.JID.User})"))
    except Exception:
        logger.debug("Could not fetch self JID", exc_info=True)

    try:
        for grp in client.get_joined_groups():
            jid_str = Jid2String(grp.JID)
            if jid_str not in seen_jids:
                seen_jids.add(jid_str)
                gname = grp.GroupName.Name or jid_str
                chats.append(ChatTarget(jid=jid_str, name=f"[Group] {gname}"))
    except Exception:
        logger.warning("Could not fetch joined groups", exc_info=True)

    try:
        for contact in client.contact.get_all_contacts():
            jid_str = Jid2String(contact.JID)
            if jid_str not in seen_jids:
                seen_jids.add(jid_str)
                info = contact.Info
                label = (
                    info.FullName
                    or info.FirstName
                    or info.PushName
                    or info.BusinessName
                    or f"+{contact.JID.User}"
                )
                chats.append(ChatTarget(jid=jid_str, name=f"[Chat] {label} (+{contact.JID.User})"))
    except Exception:
        logger.warning("Could not fetch contacts", exc_info=True)

    return chats


def _prompt_group_lists_wizard(client: NewClient, store: CollatorStore) -> None:
    """List every joined group one at a time and let the user add it to a new or existing list."""
    groups = client.get_joined_groups()
    if not groups:
        print("\nNo joined WhatsApp groups found on this account.")
        return

    print(f"\n=== Found {len(groups)} Joined WhatsApp Group(s) ===")
    print("Review each group one at a time to add it to a new or existing list.\n")

    for idx, grp in enumerate(groups, start=1):
        gname = grp.GroupName.Name or "(Unnamed Group)"
        gjid = Jid2String(grp.JID)
        target = ChatTarget(jid=gjid, name=gname)

        while True:
            print(f"[{idx}/{len(groups)}] Group: {gname} ({gjid})")
            list_names = list(store.lists.keys())
            if list_names:
                print("  Existing lists:")
                for l_idx, lname in enumerate(list_names, start=1):
                    count = len(store.lists[lname].groups)
                    print(f"    {l_idx}. {lname} ({count} group(s))")
            else:
                print("  (No lists created yet)")

            print("    n. Create a NEW list and add this group")
            print("    s. Skip this group")
            print("    d. Done reviewing groups")

            choice = input("  Choose option: ").strip()
            low = choice.lower()

            if low == "s" or low == "":
                break
            if low == "d":
                return
            if low == "n":
                new_name = input("  Enter new list name: ").strip()
                if not new_name:
                    print("  List name cannot be empty.\n")
                    continue
                store.add_group_to_list(new_name, target)
                print(f"  -> Added '{gname}' to list '{new_name}'.\n")
                break
            if choice.isdigit():
                num = int(choice)
                if 1 <= num <= len(list_names):
                    chosen = list_names[num - 1]
                    store.add_group_to_list(chosen, target)
                    print(f"  -> Added '{gname}' to list '{chosen}'.\n")
                    break
            print("  Invalid choice, please try again.\n")


def _prompt_receivers(existing_chats: list[ChatTarget]) -> list[ChatTarget]:
    """Let the user select from existing previous chats and/or manually enter phone numbers/JIDs."""
    selected: list[ChatTarget] = []
    seen: set[str] = set()

    def _add(target: ChatTarget) -> None:
        if target.jid not in seen:
            seen.add(target.jid)
            selected.append(target)

    while True:
        print("\n  Select destination receiver(s):")
        print("    1. Choose from existing previous chats")
        print("    2. Manually enter a phone number or JID")
        print("    d. Done selecting receivers" + (f" ({len(selected)} selected)" if selected else ""))

        mode = input("  Choice: ").strip().lower()
        if mode == "d":
            if not selected:
                print("  Please select or enter at least one receiver.")
                continue
            return selected

        if mode == "1":
            if not existing_chats:
                print("  No existing chats found. Try manual entry (option 2).")
                continue
            query = input("  Filter chats by name/number (or press Enter for all): ").strip().lower()
            filtered = [
                c for c in existing_chats if not query or query in c.name.lower() or query in c.jid.lower()
            ]
            if not filtered:
                print("  No chats matched that filter.")
                continue
            shown = filtered[:30]
            for idx, chat in enumerate(shown, start=1):
                print(f"    {idx}. {chat.name}")
            if len(filtered) > 30:
                print(f"    ... ({len(filtered) - 30} more; narrow your filter to see them)")
            picks = input("  Enter number(s) separated by commas (e.g. 1,3): ").strip()
            for part in picks.split(","):
                part = part.strip()
                if part.isdigit():
                    i = int(part)
                    if 1 <= i <= len(shown):
                        _add(shown[i - 1])
                        print(f"    -> Added {shown[i - 1].name}")

        elif mode == "2":
            raw = input("  Enter phone number with country code (e.g. 15551234567) or JID: ").strip()
            target = parse_receiver_input(raw)
            if target:
                _add(target)
                print(f"    -> Added {target.name} ({target.jid})")
            else:
                print("  Could not parse that phone number or JID.")


def _prompt_actions(existing_chats: list[ChatTarget]) -> list[RuleAction]:
    """Let the user choose one or more actions to trigger on matching group messages."""
    print("\n=== Available Trigger Actions ===")
    for idx, act in enumerate(ACTION_ORDER, start=1):
        print(f"  {idx}. [{act}] {ACTION_DESCRIPTIONS[act]}")

    while True:
        raw = input("Choose action number(s) separated by commas (e.g. 1 or 1,5): ").strip()
        chosen_types: list[ActionType] = []
        for part in raw.split(","):
            part = part.strip()
            if part.isdigit() and 1 <= int(part) <= len(ACTION_ORDER):
                act = ACTION_ORDER[int(part) - 1]
                if act not in chosen_types:
                    chosen_types.append(act)
        if chosen_types:
            break
        print("Please choose at least one valid action number.")

    actions: list[RuleAction] = []
    for act in chosen_types:
        if act == "forward":
            print("\nConfigure [forward] receivers:")
            receivers = _prompt_receivers(existing_chats)
            actions.append(RuleAction(action_type="forward", receivers=receivers))
        elif act == "digest":
            print("\nConfigure [digest] receivers:")
            receivers = _prompt_receivers(existing_chats)
            mins_raw = input("  Flush digest every how many minutes? [15]: ").strip()
            mins = int(mins_raw) if mins_raw.isdigit() and int(mins_raw) > 0 else 15
            actions.append(RuleAction(action_type="digest", receivers=receivers, batch_minutes=mins))
        elif act == "agy_reply":
            print("\nConfigure [agy_reply] receivers (where Antigravity's output will be sent):")
            receivers = _prompt_receivers(existing_chats)
            prefix = input(
                "  Prompt prefix [Summarize or respond concisely to this WhatsApp group message:]: "
            ).strip()
            actions.append(
                RuleAction(
                    action_type="agy_reply",
                    receivers=receivers,
                    agy_prompt_prefix=prefix
                    or "Summarize or respond concisely to this WhatsApp group message:",
                )
            )
        elif act == "react_emoji":
            emoji = input("\nEnter emoji to react with [👍]: ").strip() or "👍"
            actions.append(RuleAction(action_type="react_emoji", emoji=emoji))
        elif act == "log_file":
            path = input("\nEnter JSONL log file path [collated_messages.jsonl]: ").strip()
            actions.append(RuleAction(action_type="log_file", log_path=path or "collated_messages.jsonl"))

    return actions


def run_setup_wizard(client: NewClient, store: CollatorStore) -> None:
    """Interactive wizard for curating group lists and attaching trigger rules."""
    _prompt_group_lists_wizard(client, store)
    if not store.lists:
        print("\nNo group lists exist yet. Run again with --setup to create one.")
        return

    existing_chats = collect_existing_chats(client)

    while True:
        list_names = list(store.lists.keys())
        print("\n=== Configure Trigger Rule for a Group List ===")
        for idx, lname in enumerate(list_names, start=1):
            print(f"  {idx}. {lname} ({len(store.lists[lname].groups)} group(s))")
        print("  d. Done configuring rules & start collator")

        choice = input("Select a list number: ").strip().lower()
        if choice == "d":
            break
        if choice.isdigit() and 1 <= int(choice) <= len(list_names):
            lname = list_names[int(choice) - 1]
            actions = _prompt_actions(existing_chats)
            rule = store.add_rule(lname, actions)
            print(f"\nSaved rule '{rule.id}' for list '{lname}' with {len(actions)} action(s).")
        else:
            print("Invalid selection.")


def run_manage_menu(client: NewClient, store: CollatorStore) -> None:
    """Interactive menu to view, edit, or delete saved group lists and rules."""
    while True:
        print("\n=== Manage Group Lists & Rules ===")
        print("  1. Scan joined groups & add to lists")
        print("  2. View saved lists and rules")
        print("  3. Delete a group list")
        print("  4. Add a new trigger rule to an existing list")
        print("  5. Start the collator now")

        choice = input("Choose option: ").strip()
        if choice == "1":
            _prompt_group_lists_wizard(client, store)
        elif choice == "2":
            if not store.lists:
                print("  (No lists saved)")
            for lname, gl in store.lists.items():
                print(f"  List '{lname}':")
                for g in gl.groups:
                    print(f"    - {g.name} ({g.jid})")
            for r in store.rules:
                acts = ", ".join(a.action_type for a in r.actions)
                print(f"  Rule {r.id}: list='{r.list_name}' enabled={r.enabled} actions=[{acts}]")
        elif choice == "3":
            names = list(store.lists.keys())
            for idx, n in enumerate(names, start=1):
                print(f"    {idx}. {n}")
            pick = input("  List number to delete: ").strip()
            if pick.isdigit() and 1 <= int(pick) <= len(names):
                deleted = names[int(pick) - 1]
                store.delete_list(deleted)
                print(f"  Deleted list '{deleted}'.")
        elif choice == "4":
            run_setup_wizard(client, store)
        elif choice == "5":
            return


class GroupCollator:
    """Real-time WhatsApp group message listener and action executor."""

    def __init__(self, settings: Settings, store: CollatorStore, db_path: Path) -> None:
        self.settings = settings
        self.store = store
        self.db_path = db_path
        self.runner = AgyRunner(settings, SessionStore(settings.session_db_path))
        self.seen_ids = DedupeCache(maxlen=2048)
        self.sent_ids = DedupeCache(maxlen=2048)
        self.group_names: dict[str, str] = {}
        self.digest_buffers: dict[tuple[str, int], list[str]] = {}
        self.digest_last_flush: dict[tuple[str, int], float] = {}
        self.connected_event = threading.Event()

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
            logger.info("Connected to WhatsApp!")
            self.connected_event.set()

        @self.client.event(MessageEv)
        def on_message(client: NewClient, event: MessageEv) -> None:
            msg_id = event.Info.ID
            if not self.seen_ids.add_if_new(msg_id) or self.sent_ids.contains(msg_id):
                return

            src = event.Info.MessageSource
            if not src.IsGroup:
                return

            group_jid = Jid2String(src.Chat)
            matches = self.store.get_matching_rules(group_jid)
            if not matches:
                return

            text = extract_neonize_text(event)
            if not text:
                return

            sender_name = event.Info.Pushname or f"+{src.Sender.User}"
            asyncio.run_coroutine_threadsafe(
                self._execute_matches(client, event, group_jid, sender_name, text, matches),
                self._loop,
            )

    def _resolve_group_name(self, client: NewClient, chat_jid: Any, group_jid: str) -> str:
        if group_jid in self.group_names:
            return self.group_names[group_jid]
        for gl in self.store.lists.values():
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

    async def _send_text(self, client: NewClient, jid_str: str, text: str) -> None:
        user, _, server = jid_str.partition("@")
        target_jid = build_jid(user.partition(":")[0], server or "s.whatsapp.net")
        for chunk in split_message(text, MAX_WHATSAPP_CHARS):
            resp = await asyncio.to_thread(client.send_message, target_jid, chunk)
            if getattr(resp, "ID", ""):
                self.sent_ids.add_if_new(resp.ID)

    async def _execute_matches(
        self,
        client: NewClient,
        event: MessageEv,
        group_jid: str,
        sender_name: str,
        text: str,
        matches: list[tuple[Any, Any]],
    ) -> None:
        src = event.Info.MessageSource
        group_name = self._resolve_group_name(client, src.Chat, group_jid)
        formatted = f"[{group_name}] {sender_name}: {text}"

        for gl, rule in matches:
            for idx, action in enumerate(rule.actions):
                try:
                    if action.action_type == "forward":
                        for rec in action.receivers:
                            await self._send_text(client, rec.jid, formatted)

                    elif action.action_type == "digest":
                        key = (rule.id, idx)
                        self.digest_buffers.setdefault(key, []).append(formatted)
                        self.digest_last_flush.setdefault(key, time.monotonic())

                    elif action.action_type == "agy_reply":
                        prompt = f"{action.agy_prompt_prefix}\n\n{formatted}"
                        res = await self.runner.handle_message(f"collator-{rule.id}", prompt)
                        out = f"[{group_name} -> Antigravity]\n{res.reply}"
                        for rec in action.receivers:
                            await self._send_text(client, rec.jid, out)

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
                except Exception:
                    logger.exception("Error executing action '%s' for rule %s", action.action_type, rule.id)

    async def _digest_loop(self) -> None:
        while True:
            await asyncio.sleep(30)
            now = time.monotonic()
            for rule in self.store.rules:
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
                                await self._send_text(self.client, rec.jid, header + batch)
                            except Exception:
                                logger.exception("Failed flushing digest to %s", rec.jid)

    def start(self, *, force_setup: bool = False, manage: bool = False) -> None:
        """Connect to WhatsApp, run first-run setup if needed, and listen for messages."""
        conn_thread = threading.Thread(target=self.client.connect, daemon=True)
        conn_thread.start()

        logger.info("Connecting to WhatsApp (scan QR code if prompted)...")
        self.connected_event.wait()

        if manage:
            run_manage_menu(self.client, self.store)
        elif force_setup or not self.store.is_configured:
            print("\nFirst-run setup: let's organize your WhatsApp groups into lists and set actions.")
            run_setup_wizard(self.client, self.store)

        asyncio.run_coroutine_threadsafe(self._digest_loop(), self._loop)
        logger.info(
            "Group collator active (%d list(s), %d rule(s)). Press Ctrl+C to stop.",
            len(self.store.lists),
            len(self.store.rules),
        )
        try:
            conn_thread.join()
        except KeyboardInterrupt:
            logger.info("Stopping group collator.")


def main() -> None:
    parser = argparse.ArgumentParser(description="WhatsApp Group List Manager & Auto-Collator")
    parser.add_argument("--setup", action="store_true", help="Run the group list & rule setup wizard")
    parser.add_argument("--manage", action="store_true", help="Manage saved group lists and rules")
    parser.add_argument(
        "--config",
        default=os.getenv("COLLATOR_CONFIG_PATH", "collator_config.json"),
        help="Path to collator_config.json",
    )
    args = parser.parse_args()

    cfg = load_settings()
    store = CollatorStore(Path(args.config))
    db_path = Path(os.getenv("LOCAL_WA_DB_PATH", "whatsapp_local.sqlite3"))
    collator = GroupCollator(cfg, store, db_path)
    collator.start(force_setup=args.setup, manage=args.manage)


if __name__ == "__main__":
    main()
