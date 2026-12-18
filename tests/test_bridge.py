"""Tests for the WhatsApp-to-Antigravity bridge."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from pathlib import Path

from fastapi.testclient import TestClient

from agy_runner import AgyResult, AgyRunner
from call_store import BUILTIN_CALL_REPLIES, CallStore
from collator_store import ChatTarget, CollatorStore, RuleAction
from config import Settings, normalize_phone
from export_group_links import collect_and_write_group_links
from group_collator import parse_receiver_input
from local_whatsapp import extract_neonize_media_info, extract_neonize_text, should_process_local_message
from server import create_app
from session_store import DedupeCache, SessionStore
from whatsapp_client import MetaWhatsAppClient, WhatsAppClient, split_message


class FakeWhatsAppClient(WhatsAppClient):
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send_text(self, recipient: str, text: str) -> None:
        self.sent.append((recipient, text))


class FakeAgyRunner(AgyRunner):
    def __init__(self, settings: Settings, store: SessionStore) -> None:
        super().__init__(settings, store)
        self.calls: list[tuple[str, str]] = []

    async def handle_message(self, sender: str, text: str) -> AgyResult:
        self.calls.append((sender, text))
        return AgyResult(reply=f"Echo: {text}", conversation_id="conv-123")


def _make_settings(tmp_path: Path, **overrides: object) -> Settings:
    defaults = dict(
        whatsapp_provider="meta",
        allowed_senders=frozenset({"15551234567"}),
        meta_verify_token="secret-verify",
        meta_access_token="token",
        meta_phone_number_id="12345",
        meta_app_secret="app-secret",
        meta_api_version="v21.0",
        twilio_account_sid="AC123",
        twilio_auth_token="",
        twilio_whatsapp_from="whatsapp:+14155238886",
        agy_executable="agy",
        agy_workdir=tmp_path,
        agy_mode="auto",
        agy_model="",
        agy_skip_permissions=False,
        agy_timeout_seconds=30,
        port=8000,
        session_db_path=tmp_path / "sessions.json",
    )
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def test_normalize_phone() -> None:
    assert normalize_phone("whatsapp:+1 (555) 123-4567") == "15551234567"
    assert normalize_phone("+44 7700 900077") == "447700900077"


def test_split_message() -> None:
    chunks = split_message("hello world\nsecond line", max_len=12)
    assert chunks == ["hello world", "second line"]
    assert split_message("", max_len=10) == ["(empty response)"]


def test_meta_webhook_verification(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(settings=cfg, wa_client=FakeWhatsAppClient())
    client = TestClient(app)

    ok = client.get(
        "/webhook",
        params={"hub.mode": "subscribe", "hub.verify_token": "secret-verify", "hub.challenge": "999"},
    )
    assert ok.status_code == 200
    assert ok.text == "999"

    bad = client.get(
        "/webhook",
        params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "999"},
    )
    assert bad.status_code == 403


def test_meta_webhook_allows_authorized_and_blocks_unauthorized(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    wa = FakeWhatsAppClient()
    store = SessionStore(cfg.session_db_path)
    runner = FakeAgyRunner(cfg, store)
    app = create_app(settings=cfg, wa_client=wa, runner=runner)
    client = TestClient(app)

    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.1",
                                    "from": "15551234567",
                                    "type": "text",
                                    "text": {"body": "Hi Antigravity"},
                                },
                                {
                                    "id": "wamid.2",
                                    "from": "19998887777",
                                    "type": "text",
                                    "text": {"body": "Unauthorized"},
                                },
                            ]
                        }
                    }
                ]
            }
        ]
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = "sha256=" + hmac.new(b"app-secret", raw, hashlib.sha256).hexdigest()

    resp = client.post(
        "/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert resp.status_code == 200
    assert runner.calls == [("15551234567", "Hi Antigravity")]
    assert wa.sent == [("15551234567", "Echo: Hi Antigravity")]

    # Duplicate message ID should be ignored
    resp2 = client.post(
        "/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert resp2.status_code == 200
    assert len(runner.calls) == 1


def test_meta_webhook_rejects_bad_signature(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(settings=cfg, wa_client=FakeWhatsAppClient())
    client = TestClient(app)

    resp = client.post(
        "/webhook",
        json={"entry": []},
        headers={"X-Hub-Signature-256": "sha256=deadbeef"},
    )
    assert resp.status_code == 403


def test_twilio_webhook_flow(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path, whatsapp_provider="twilio")
    wa = FakeWhatsAppClient()
    store = SessionStore(cfg.session_db_path)
    runner = FakeAgyRunner(cfg, store)
    app = create_app(settings=cfg, wa_client=wa, runner=runner)
    client = TestClient(app)

    resp = client.post(
        "/twilio/webhook",
        data={
            "MessageSid": "SM123",
            "From": "whatsapp:+15551234567",
            "Body": "Check status",
        },
    )
    assert resp.status_code == 200
    assert "<Response/>" in resp.text
    assert runner.calls == [("15551234567", "Check status")]
    assert wa.sent == [("15551234567", "Echo: Check status")]


def test_agy_runner_slash_commands(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    store = SessionStore(cfg.session_db_path)
    runner = AgyRunner(cfg, store)

    async def _run() -> None:
        help_res = await runner.handle_message("15551234567", "/help")
        assert "/new" in help_res.reply

        mode_res = await runner.handle_message("15551234567", "/mode plan")
        assert "plan" in mode_res.reply

        bad_mode = await runner.handle_message("15551234567", "/mode invalid")
        assert not bad_mode.ok

        await store.update("15551234567", conversation_id="conv-abc")
        status_res = await runner.handle_message("15551234567", "/status")
        assert "conv-abc" in status_res.reply
        assert "plan" in status_res.reply

        reset_res = await runner.handle_message("15551234567", "/new")
        assert reset_res.conversation_id is None
        assert (await store.get("15551234567")).conversation_id is None

    asyncio.run(_run())


def test_local_whatsapp_message_filtering() -> None:
    allowed = frozenset({"15551234567"})
    # Group messages are ignored
    assert not should_process_local_message(
        is_group=True,
        is_from_me=False,
        chat_user="15551234567",
        sender_user="15551234567",
        allow_self_chat=True,
        allowed_senders=allowed,
    )
    # Self-chat ("Message Yourself") is allowed when allow_self_chat=True
    assert should_process_local_message(
        is_group=False,
        is_from_me=True,
        chat_user="15551234567",
        sender_user="15551234567",
        allow_self_chat=True,
        allowed_senders=allowed,
    )
    # Outbound messages from me to someone else are ignored
    assert not should_process_local_message(
        is_group=False,
        is_from_me=True,
        chat_user="19998887777",
        sender_user="15551234567",
        allow_self_chat=True,
        allowed_senders=allowed,
    )
    # Unauthorized sender is blocked
    assert not should_process_local_message(
        is_group=False,
        is_from_me=False,
        chat_user="19998887777",
        sender_user="19998887777",
        allow_self_chat=True,
        allowed_senders=allowed,
    )


def test_local_whatsapp_extract_text_and_dedupe() -> None:
    from neonize.events import MessageEv

    ev = MessageEv()
    ev.Message.conversation = "  hello local agy  "
    assert extract_neonize_text(ev) == "hello local agy"

    ev2 = MessageEv()
    ev2.Message.extendedTextMessage.text = "  extended reply  "
    assert extract_neonize_text(ev2) == "extended reply"

    cache = DedupeCache(maxlen=2)
    assert cache.add_if_new("m1")
    assert cache.contains("m1")
    assert not cache.add_if_new("m1")


def test_collator_store_and_receiver_parsing(tmp_path: Path) -> None:
    cfg_path = tmp_path / "collator_config.json"
    store = CollatorStore(cfg_path)
    assert not store.is_configured

    g1 = ChatTarget(jid="11111@g.us", name="Project Alpha")
    g2 = ChatTarget(jid="22222@g.us", name="Alerts")
    store.add_group_to_list("Work", g1)
    store.add_group_to_list("Work", g2)
    # Duplicate group should not be added twice
    store.add_group_to_list("Work", g1)
    assert len(store.lists["Work"].groups) == 2

    rec = parse_receiver_input("+1 (555) 987-6543")
    assert rec is not None
    assert rec.jid == "15559876543@s.whatsapp.net"

    grp_rec = parse_receiver_input("99999@g.us")
    assert grp_rec is not None and grp_rec.jid == "99999@g.us"

    store.add_rule(
        "Work",
        [RuleAction(action_type="forward", receivers=[rec])],
    )
    assert store.is_configured

    # Reload from disk and verify persistence + matching
    reloaded = CollatorStore(cfg_path)
    matches = reloaded.get_matching_rules("11111@g.us")
    assert len(matches) == 1
    assert matches[0][0].name == "Work"
    assert matches[0][1].actions[0].action_type == "forward"
    assert reloaded.get_matching_rules("00000@g.us") == []

    assert reloaded.remove_group_from_list("Work", "22222@g.us")
    assert len(reloaded.lists["Work"].groups) == 1
    assert reloaded.delete_list("Work")
    assert reloaded.rules == []


def test_export_group_links(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from neonize.exc import GetGroupInviteLinkError

    class FakeClient:
        def get_joined_groups(self):
            return [
                SimpleNamespace(JID="g1", GroupName=SimpleNamespace(Name="Admin Group 1")),
                SimpleNamespace(JID="g2", GroupName=SimpleNamespace(Name="Member Only Group")),
                SimpleNamespace(JID="g3", GroupName=SimpleNamespace(Name="Admin Group 2")),
            ]

        def get_group_invite_link(self, jid: str, revoke: bool = False) -> str:
            if jid == "g1":
                return "https://chat.whatsapp.com/ABC123"
            if jid == "g2":
                raise GetGroupInviteLinkError("not-authorized")
            return "https://chat.whatsapp.com/XYZ789"

    out_file = tmp_path / "group_links.txt"
    exported, skipped = collect_and_write_group_links(FakeClient(), out_file)
    assert exported == 2
    assert skipped == 1
    assert out_file.read_text(encoding="utf-8") == (
        "https://chat.whatsapp.com/ABC123\nhttps://chat.whatsapp.com/XYZ789\n"
    )


def test_web_control_panel_api(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    wa = FakeWhatsAppClient()
    store = SessionStore(cfg.session_db_path)
    runner = FakeAgyRunner(cfg, store)
    c_store = CollatorStore(tmp_path / "collator.json")
    app = create_app(settings=cfg, wa_client=wa, runner=runner, collator_store=c_store)
    client = TestClient(app)

    # Index HTML & README endpoint
    idx = client.get("/")
    assert idx.status_code == 200
    assert "readmeBtn" in idx.text

    readme = client.get("/api/readme")
    assert readme.status_code == 200
    assert "Antigravity WhatsApp Bridge" in readme.json()["markdown"]

    # Status & toggles
    st = client.get("/api/status")
    assert st.status_code == 200
    assert st.json()["state"] == "disconnected"

    # Collator list & rule CRUD via API
    res_list = client.post("/api/collator/lists", json={"name": "Ops"})
    assert res_list.status_code == 200
    res_grp = client.post(
        "/api/collator/lists/Ops/groups",
        json={"jid": "111@g.us", "name": "Ops Alerts"},
    )
    assert res_grp.status_code == 200
    assert len(res_grp.json()["groups"]) == 1

    res_rule = client.post(
        "/api/collator/rules",
        json={
            "list_name": "Ops",
            "actions": [{"action_type": "forward", "receivers": [{"jid": "15551234567", "name": "Me"}]}],
        },
    )
    assert res_rule.status_code == 200
    rule_id = res_rule.json()["id"]

    # Agy test endpoint
    agy_res = client.post("/api/agy/test", json={"prompt": "ping"})
    assert agy_res.status_code == 200
    assert agy_res.json()["reply"] == "Echo: ping"

    # Delete rule & list
    assert client.delete(f"/api/collator/rules/{rule_id}").status_code == 200
    assert client.delete("/api/collator/lists/Ops").status_code == 200


def test_direct_send_and_collator_stream(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    wa = FakeWhatsAppClient()
    store = SessionStore(cfg.session_db_path)
    runner = FakeAgyRunner(cfg, store)
    c_store = CollatorStore(tmp_path / "collator.json")
    c_store.add_group_to_list("VIP", ChatTarget(jid="111@g.us", name="VIP 1"))
    c_store.add_group_to_list("VIP", ChatTarget(jid="222@g.us", name="VIP 2"))

    app = create_app(settings=cfg, wa_client=wa, runner=runner, collator_store=c_store)
    client = TestClient(app)

    # Direct send when disconnected returns 409 Conflict
    res_disconn = client.post("/api/whatsapp/send", json={"target": "15551234567", "text": "hi"})
    assert res_disconn.status_code == 409

    # Stream endpoint returns 404 for unknown list, and 200 with group_jids for known list
    assert client.get("/api/collator/stream/Unknown").status_code == 404
    stream_res = client.get("/api/collator/stream/VIP")
    assert stream_res.status_code == 200
    assert stream_res.json()["group_jids"] == ["111@g.us", "222@g.us"]


def test_call_store_and_api(tmp_path: Path) -> None:
    from datetime import datetime

    cl_store = CallStore(tmp_path / "call_config.json")
    cl_store.update_config(
        {
            "auto_reject_enabled": True,
            "auto_reject_scope": "specific",
            "specific_numbers": ["15551112222"],
            "quiet_hours_enabled": True,
            "quiet_start": "22:00",
            "quiet_end": "07:00",
            "auto_reply_enabled": True,
            "reply_mode": "builtin",
            "builtin_reply_index": 1,
            "forward_missed_enabled": True,
            "forward_receivers": [{"jid": "15559998888@s.whatsapp.net", "name": "Backup"}],
        }
    )

    assert cl_store.config.resolve_reply_text() == BUILTIN_CALL_REPLIES[1]
    cl_store.update_config({"reply_mode": "custom", "custom_reply_text": "Custom busy text"})
    assert cl_store.config.resolve_reply_text() == "Custom busy text"

    night = datetime(2026, 12, 6, 23, 30)
    day = datetime(2026, 12, 6, 12, 0)
    assert cl_store.should_auto_reject("15551112222", frozenset(), now=night)
    assert not cl_store.should_auto_reject("15553334444", frozenset(), now=night)
    assert not cl_store.should_auto_reject("15551112222", frozenset(), now=day)

    cfg = _make_settings(tmp_path)
    app = create_app(
        settings=cfg,
        wa_client=FakeWhatsAppClient(),
        runner=FakeAgyRunner(cfg, SessionStore(cfg.session_db_path)),
        collator_store=CollatorStore(tmp_path / "collator.json"),
        call_store=cl_store,
    )
    client = TestClient(app)

    res_get = client.get("/api/calls/config")
    assert res_get.status_code == 200
    assert res_get.json()["config"]["auto_reject_enabled"] is True
    assert len(res_get.json()["builtin_replies"]) == len(BUILTIN_CALL_REPLIES)

    res_post = client.post("/api/calls/config", json={"auto_reject_scope": "all"})
    assert res_post.status_code == 200
    assert res_post.json()["config"]["auto_reject_scope"] == "all"


def test_edit_group_list_via_put_endpoint(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    c_store = CollatorStore(tmp_path / "collator.json")
    c_store.add_group_to_list("Team", ChatTarget(jid="111@g.us", name="Group A"))

    app = create_app(
        settings=cfg,
        wa_client=FakeWhatsAppClient(),
        runner=FakeAgyRunner(cfg, SessionStore(cfg.session_db_path)),
        collator_store=c_store,
    )
    client = TestClient(app)

    res = client.put(
        "/api/collator/lists/Team/groups",
        json={
            "groups": [
                {"jid": "222@g.us", "name": "Group B"},
                {"jid": "333@g.us", "name": "Group C"},
                {"jid": "222@g.us", "name": "Group B"},
            ]
        },
    )
    assert res.status_code == 200
    groups = res.json()["groups"]
    assert [g["jid"] for g in groups] == ["222@g.us", "333@g.us"]


def test_extract_ephemeral_and_media_messages() -> None:
    from neonize.events import MessageEv

    # Disappearing / ephemeral message wrapper
    ev_eph = MessageEv()
    ev_eph.Message.ephemeralMessage.message.extendedTextMessage.text = "disappearing group text"
    assert extract_neonize_text(ev_eph) == "disappearing group text"

    # Image with caption and voice note placeholder
    ev_img = MessageEv()
    ev_img.Message.imageMessage.caption = "look at this"
    assert extract_neonize_text(ev_img, include_media_placeholders=True) == "[Image] look at this"

    ev_ptt = MessageEv()
    ev_ptt.Message.audioMessage.PTT = True
    assert extract_neonize_text(ev_ptt) == ""
    assert extract_neonize_text(ev_ptt, include_media_placeholders=True) == "[Voice Note]"


def test_extract_media_info_and_media_endpoint(tmp_path: Path) -> None:
    from neonize.events import MessageEv

    ev_img = MessageEv()
    ev_img.Message.imageMessage.caption = "photo"
    ev_img.Message.imageMessage.mimetype = "image/png"
    info_img = extract_neonize_media_info(ev_img)
    assert info_img is not None
    assert info_img["kind"] == "image" and info_img["ext"] == ".png"

    ev_vid = MessageEv()
    ev_vid.Message.videoMessage.caption = "clip"
    info_vid = extract_neonize_media_info(ev_vid)
    assert info_vid is not None and info_vid["kind"] == "video"

    ev_aud = MessageEv()
    ev_aud.Message.audioMessage.PTT = True
    info_aud = extract_neonize_media_info(ev_aud)
    assert info_aud is not None and info_aud["kind"] == "audio" and info_aud["ptt"] is True

    # Test /api/media/{filename}
    cfg = _make_settings(tmp_path)
    app = create_app(
        settings=cfg,
        wa_client=FakeWhatsAppClient(),
        runner=FakeAgyRunner(cfg, SessionStore(cfg.session_db_path)),
        collator_store=CollatorStore(tmp_path / "collator.json"),
    )
    client = TestClient(app)
    assert client.get("/api/media/nonexistent.jpg").status_code == 404


def test_media_cache_pruning_history_sync_and_direct_persistence(tmp_path: Path, monkeypatch) -> None:
    import os
    from neonize.events import HistorySyncEv
    from wa_service import EventBus, WhatsAppService

    media_dir = tmp_path / "media"
    media_dir.mkdir()
    direct_path = tmp_path / "direct_messages.json"
    monkeypatch.setenv("MEDIA_CACHE_DIR", str(media_dir))
    monkeypatch.setenv("DIRECT_HISTORY_PATH", str(direct_path))

    cfg = _make_settings(tmp_path)
    store = SessionStore(cfg.session_db_path)
    bus = EventBus()
    svc = WhatsAppService(
        cfg,
        store,
        CollatorStore(tmp_path / "collator.json"),
        FakeAgyRunner(cfg, store),
        bus,
        call_store=CallStore(tmp_path / "calls.json"),
    )

    # 1. Media cache pruning deletes oldest files first
    f1 = media_dir / "old.bin"
    f2 = media_dir / "mid.bin"
    f3 = media_dir / "new.bin"
    f1.write_bytes(b"a" * 100)
    f2.write_bytes(b"b" * 100)
    f3.write_bytes(b"c" * 100)
    os.utime(f1, (1000, 1000))
    os.utime(f2, (2000, 2000))
    os.utime(f3, (3000, 3000))

    removed = svc.prune_media_cache(max_bytes=200)
    assert removed == 1
    assert not f1.exists()
    assert f2.exists() and f3.exists()

    # 2. HistorySyncEv populates group messages (chronological) and direct history
    hs = HistorySyncEv()
    g_conv = hs.Data.conversations.add()
    g_conv.ID = "12345@g.us"
    g_conv.name = "Dev Group"
    m_late = g_conv.messages.add()
    m_late.message.key.ID = "msg-2"
    m_late.message.messageTimestamp = 2000
    m_late.message.pushName = "Bob"
    m_late.message.message.conversation = "Second"
    m_early = g_conv.messages.add()
    m_early.message.key.ID = "msg-1"
    m_early.message.messageTimestamp = 1000
    m_early.message.pushName = "Alice"
    m_early.message.message.conversation = "First"

    d_conv = hs.Data.conversations.add()
    d_conv.ID = "15551234567@s.whatsapp.net"
    dm = d_conv.messages.add()
    dm.message.key.ID = "dm-1"
    dm.message.key.fromMe = False
    dm.message.messageTimestamp = 1500
    dm.message.pushName = "Tester"
    dm.message.message.conversation = "Hello from history"

    added = svc.process_history_sync(None, hs)
    assert added == 3
    assert [m["data"]["text"] for m in bus.recent_group_messages] == ["First", "Second"]
    assert svc.group_names["12345@g.us"] == "Dev Group"

    # 3. Direct chat history persistence & API endpoint
    svc.record_direct_message("15551234567@s.whatsapp.net", "Me", "Reply", True)
    assert direct_path.exists()

    app = create_app(
        settings=cfg,
        wa_client=FakeWhatsAppClient(),
        runner=FakeAgyRunner(cfg, store),
        wa_service=svc,
    )
    client = TestClient(app)
    res = client.get("/api/whatsapp/direct/15551234567@s.whatsapp.net")
    assert res.status_code == 200
    msgs = res.json()["messages"]
    assert [m["text"] for m in msgs] == ["Hello from history", "Reply"]


def test_forwarded_and_wrapped_messages() -> None:
    from neonize.events import MessageEv

    ev_dev = MessageEv()
    ev_dev.Message.deviceSentMessage.message.extendedTextMessage.text = "forwarded from phone"
    assert extract_neonize_text(ev_dev) == "forwarded from phone"

    ev_child = MessageEv()
    ev_child.Message.associatedChildMessage.message.imageMessage.caption = "album photo"
    assert extract_neonize_text(ev_child, include_media_placeholders=True) == "[Image] album photo"
    info_child = extract_neonize_media_info(ev_child)
    assert info_child is not None and info_child["kind"] == "image"

    ev_ptv = MessageEv()
    ev_ptv.Message.groupMentionedMessage.message.ptvMessage.caption = "clip"
    assert extract_neonize_text(ev_ptv, include_media_placeholders=True) == "[Video Note] clip"
    info_ptv = extract_neonize_media_info(ev_ptv)
    assert info_ptv is not None and info_ptv["kind"] == "video"

    ev_bot_fwd = MessageEv()
    ev_bot_fwd.Message.botForwardedMessage.message.conversation = "bot forwarded"
    assert extract_neonize_text(ev_bot_fwd) == "bot forwarded"


def test_cross_group_dedupe_and_timestamp(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace
    from neonize.events import MessageEv
    from session_store import ContentDedupeCache
    from wa_service import EventBus, WhatsAppService, _format_message_timestamp, compute_message_fingerprint

    # 1. ContentDedupeCache TTL + release + persistence
    dedupe_file = tmp_path / "forward_dedupe.json"
    cache = ContentDedupeCache(persist_path=dedupe_file)
    assert cache.claim_if_new("rec1:fp1", 60.0, now=1000.0)
    assert not cache.claim_if_new("rec1:fp1", 60.0, now=1030.0)
    assert cache.claim_if_new("rec1:fp1", 60.0, now=1061.0)
    cache.release("rec1:fp1")
    assert cache.claim_if_new("rec1:fp1", 60.0, now=1062.0)

    # Reload from disk
    reloaded_cache = ContentDedupeCache(persist_path=dedupe_file)
    assert dedupe_file.exists()
    assert reloaded_cache.claim_if_new("rec1:fp1", 60.0, now=9999999999.0)

    # 2. Fingerprinting rules
    assert compute_message_fingerprint("ok") is None
    fp_a = compute_message_fingerprint("  Roadblock   at   Highway! \n")
    fp_b = compute_message_fingerprint("roadblock at highway!")
    assert fp_a is not None and fp_a == fp_b

    fp_m1 = compute_message_fingerprint("[Image] cap1", media_bytes=b"same-image-bytes", media_info={"kind": "image"})
    fp_m2 = compute_message_fingerprint("[Image] different", media_bytes=b"same-image-bytes", media_info={"kind": "image"})
    assert fp_m1 is not None and fp_m1 == fp_m2

    # 3. End-to-end _execute_collator_matches deduplication & timestamp
    monkeypatch.setenv("MEDIA_CACHE_DIR", str(tmp_path / "media"))
    monkeypatch.setenv("DIRECT_HISTORY_PATH", str(tmp_path / "direct.json"))
    monkeypatch.setenv("FORWARD_DEDUPE_PATH", str(tmp_path / "svc_dedupe.json"))

    cfg = _make_settings(tmp_path)
    store = SessionStore(cfg.session_db_path)
    c_store = CollatorStore(tmp_path / "collator.json")
    c_store.add_group_to_list("Road", ChatTarget(jid="111@g.us", name="Group One"))
    c_store.add_group_to_list("Road", ChatTarget(jid="222@g.us", name="Group Two"))
    rule = c_store.add_rule(
        "Road",
        [
            RuleAction(
                action_type="forward",
                receivers=[
                    ChatTarget(jid="999@s.whatsapp.net", name="Alice"),
                    ChatTarget(jid="888@s.whatsapp.net", name="Bob"),
                ],
            )
        ],
        dedupe_enabled=True,
        dedupe_window_minutes=120,
    )
    assert rule.dedupe_enabled and rule.dedupe_window_minutes == 120

    svc = WhatsAppService(cfg, store, c_store, FakeAgyRunner(cfg, store), EventBus(), call_store=CallStore(tmp_path / "calls.json"))
    sent_messages: list[tuple[str, str]] = []

    async def fake_send_text(_client, jid_str: str, text: str) -> None:
        sent_messages.append((jid_str, text))

    svc._send_text_to_jid_str = fake_send_text  # type: ignore[method-assign]

    ev1 = MessageEv()
    ev1.Info.Timestamp = 1700000000000
    ev2 = MessageEv()
    ev2.Info.Timestamp = 1700000060000
    matches = c_store.get_matching_rules("111@g.us")
    expected_ts = _format_message_timestamp(1700000000000)

    # Default on startup: include_forward_metadata is False
    assert svc.include_forward_metadata is False

    async def _run_default() -> None:
        await svc._execute_collator_matches(None, ev1, "111@g.us", "Group One", "John", "Police checkpoint near exit 5", matches)  # type: ignore[arg-type]
        await svc._execute_collator_matches(None, ev2, "222@g.us", "Group Two", "Jane", "  police checkpoint   near exit 5 ", matches)  # type: ignore[arg-type]

    asyncio.run(_run_default())
    # Only 2 sends total (once to Alice, once to Bob), second group duplicate skipped, NO metadata header
    assert len(sent_messages) == 2
    assert sent_messages[0] == ("999@s.whatsapp.net", "Police checkpoint near exit 5")

    # Toggle metadata ON via API and verify header + timestamp are attached
    app = create_app(
        settings=cfg,
        wa_client=FakeWhatsAppClient(),
        runner=FakeAgyRunner(cfg, store),
        wa_service=svc,
    )
    client = TestClient(app)
    res_meta = client.post("/api/collator/forward-metadata", json={"enabled": True})
    assert res_meta.status_code == 200
    assert res_meta.json()["include_forward_metadata"] is True

    sent_messages.clear()

    async def _run_with_meta() -> None:
        await svc._execute_collator_matches(None, ev1, "111@g.us", "Group One", "John", "Another unique traffic alert", matches)  # type: ignore[arg-type]

    asyncio.run(_run_with_meta())
    assert len(sent_messages) == 2
    assert expected_ts in sent_messages[0][1]
    assert "[Group One] (" in sent_messages[0][1]
    assert "John:\n\nAnother unique traffic alert" in sent_messages[0][1]


def test_media_forwarding_direct_upload_and_no_placeholder_fallback(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace
    from neonize.events import MessageEv
    from wa_service import EventBus, WhatsAppService

    monkeypatch.setenv("MEDIA_CACHE_DIR", str(tmp_path / "media"))
    monkeypatch.setenv("DIRECT_HISTORY_PATH", str(tmp_path / "direct.json"))
    monkeypatch.setenv("FORWARD_DEDUPE_PATH", str(tmp_path / "dedupe.json"))

    cfg = _make_settings(tmp_path)
    store = SessionStore(cfg.session_db_path)
    c_store = CollatorStore(tmp_path / "collator.json")
    c_store.add_group_to_list("Media", ChatTarget(jid="111@g.us", name="Media Group"))
    c_store.add_rule(
        "Media",
        [RuleAction(action_type="forward", receivers=[ChatTarget(jid="999@s.whatsapp.net", name="Dest")])],
    )

    svc = WhatsAppService(cfg, store, c_store, FakeAgyRunner(cfg, store), EventBus(), call_store=CallStore(tmp_path / "calls.json"))
    uploaded_calls: list[tuple[bytes, object]] = []
    sent_protos: list[object] = []

    class FakeMediaClient:
        def upload(self, data: bytes, media_type=None):
            uploaded_calls.append((data, media_type))
            return SimpleNamespace(
                url="https://mmg.whatsapp.net/test",
                DirectPath="/v/test",
                FileEncSHA256=b"1234",
                FileLength=len(data),
                FileSHA256=b"5678",
                MediaKey=b"key",
            )

        def send_message(self, _jid, msg):
            sent_protos.append(msg)
            return SimpleNamespace(ID="sent-media-1")

    ev = MessageEv()
    ev.Info.Timestamp = 1700000000000
    ev.Message.imageMessage.caption = "look here"
    media_info = extract_neonize_media_info(ev)
    matches = c_store.get_matching_rules("111@g.us")
    fake_client = FakeMediaClient()

    async def _run() -> None:
        # 1. If media download failed (media_bytes=None), do NOT send "[Image]" placeholder and release dedupe key
        await svc._execute_collator_matches(
            fake_client, ev, "111@g.us", "Media Group", "Alice", "[Image] look here", matches, media_bytes=None, media_info=media_info  # type: ignore[arg-type]
        )
        assert len(sent_protos) == 0

        # 2. When media_bytes is present, upload + send actual ImageMessage with raw caption (metadata OFF)
        await svc._execute_collator_matches(
            fake_client, ev, "111@g.us", "Media Group", "Alice", "[Image] look here", matches, media_bytes=b"imgbytes", media_info=media_info  # type: ignore[arg-type]
        )

    asyncio.run(_run())
    assert len(uploaded_calls) == 1
    assert len(sent_protos) == 1
    proto_msg = sent_protos[0]
    assert proto_msg.HasField("imageMessage")  # type: ignore[attr-defined]
    assert proto_msg.imageMessage.caption == "look here"  # type: ignore[attr-defined]










