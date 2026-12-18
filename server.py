"""FastAPI web control panel & webhook server for the Antigravity WhatsApp Bridge."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agy_runner import AgyRunner
from call_store import BUILTIN_CALL_REPLIES, CallStore
from collator_store import ACTION_DESCRIPTIONS, ChatTarget, CollatorStore, RuleAction
from config import Settings, load_settings, normalize_phone
from group_collator import parse_receiver_input
from session_store import DedupeCache, SessionStore
from wa_service import EventBus, WhatsAppService
from whatsapp_client import (
    MetaWhatsAppClient,
    TwilioWhatsAppClient,
    WhatsAppClient,
    build_whatsapp_client,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("whatsapp_bridge")

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
ENV_PATH = BASE_DIR / ".env"

_local_ffmpeg = BASE_DIR / "offline_packages" / "ffmpeg"
if _local_ffmpeg.is_dir():
    os.environ["PATH"] = f"{_local_ffmpeg}{os.pathsep}{os.environ.get('PATH', '')}"

MASKED_ENV_KEYS = {
    "META_ACCESS_TOKEN",
    "META_APP_SECRET",
    "TWILIO_AUTH_TOKEN",
    "WEB_ADMIN_TOKEN",
}
EDITABLE_ENV_KEYS = [
    "WHATSAPP_PROVIDER",
    "ALLOWED_SENDERS",
    "META_VERIFY_TOKEN",
    "META_ACCESS_TOKEN",
    "META_PHONE_NUMBER_ID",
    "META_APP_SECRET",
    "TWILIO_ACCOUNT_SID",
    "TWILIO_AUTH_TOKEN",
    "TWILIO_WHATSAPP_FROM",
    "AGY_WORKDIR",
    "AGY_MODE",
    "AGY_MODEL",
    "AGY_SKIP_PERMISSIONS",
    "AGY_TIMEOUT_SECONDS",
    "LOCAL_WA_DB_PATH",
    "LOCAL_ALLOW_SELF_CHAT",
    "MEDIA_CACHE_MAX_MB",
]


class ToggleBody(BaseModel):
    enabled: bool


class CreateListBody(BaseModel):
    name: str


class AddGroupBody(BaseModel):
    jid: str
    name: str


class SetListGroupsBody(BaseModel):
    groups: list[AddGroupBody]


class RuleActionBody(BaseModel):
    action_type: str
    receivers: list[dict[str, str]] = Field(default_factory=list)
    emoji: str = "👍"
    batch_minutes: int = 15
    agy_prompt_prefix: str = "Summarize or respond concisely to this WhatsApp group message:"
    log_path: str = "collated_messages.jsonl"


class CreateRuleBody(BaseModel):
    list_name: str
    actions: list[RuleActionBody]
    dedupe_enabled: bool = True
    dedupe_window_minutes: int = 120


class AgyTestBody(BaseModel):
    prompt: str
    sender: str = "web-console"


class DirectSendBody(BaseModel):
    target: str
    text: str


class CallActionBody(BaseModel):
    action: str
    reply_text: str = ""
    forward_target: str = ""


class ConfigUpdateBody(BaseModel):
    values: dict[str, str]


def _is_sender_allowed(sender: str, settings: Settings) -> bool:
    if not settings.allowed_senders:
        return True
    return normalize_phone(sender) in settings.allowed_senders


async def _process_and_reply(
    sender: str,
    text: str,
    runner: AgyRunner,
    wa_client: WhatsAppClient,
) -> None:
    try:
        result = await runner.handle_message(sender, text)
        await wa_client.send_text(sender, result.reply)
    except Exception:
        logger.exception("Failed processing message from %s", sender)


def _extract_meta_messages(payload: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Return list of (message_id, sender_digits, text_body) from a Meta webhook payload."""
    extracted: list[tuple[str, str, str]] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for msg in value.get("messages", []):
                if msg.get("type") != "text":
                    continue
                msg_id = str(msg.get("id", ""))
                sender = normalize_phone(str(msg.get("from", "")))
                body = str(msg.get("text", {}).get("body", ""))
                if sender and body:
                    extracted.append((msg_id, sender, body))
    return extracted


def _read_env_file(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, val = stripped.partition("=")
        data[key.strip()] = val.strip()
    return data


def _write_env_file(path: Path, updates: dict[str, str]) -> None:
    existing = _read_env_file(path)
    for k, v in updates.items():
        if k not in EDITABLE_ENV_KEYS:
            continue
        if k in MASKED_ENV_KEYS and v.startswith("••••"):
            continue
        existing[k] = v.strip()
        os.environ[k] = v.strip()
    lines = [f"{k}={v}" for k, v in existing.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def create_app(
    settings: Settings | None = None,
    wa_client: WhatsAppClient | None = None,
    runner: AgyRunner | None = None,
    wa_service: WhatsAppService | None = None,
    collator_store: CollatorStore | None = None,
    call_store: CallStore | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    cfg = settings or load_settings()
    store = SessionStore(cfg.session_db_path)
    agy = runner or AgyRunner(cfg, store)
    client = wa_client or build_whatsapp_client(cfg)
    c_store = collator_store or CollatorStore(
        Path(os.getenv("COLLATOR_CONFIG_PATH", str(BASE_DIR / "collator_config.json")))
    )
    cl_store = call_store or CallStore(
        Path(os.getenv("CALL_CONFIG_PATH", str(BASE_DIR / "call_config.json")))
    )
    bus = EventBus()
    service = wa_service or WhatsAppService(cfg, store, c_store, agy, bus, call_store=cl_store)
    dedupe = DedupeCache()
    export_path = BASE_DIR / "group_links.txt"
    admin_token = os.getenv("WEB_ADMIN_TOKEN", "").strip()

    def require_admin(authorization: str = Header(default=""), x_admin_token: str = Header(default="")) -> None:
        if not admin_token:
            return
        bearer = authorization.removeprefix("Bearer ").strip()
        if bearer != admin_token and x_admin_token.strip() != admin_token:
            raise HTTPException(status_code=401, detail="Unauthorized: invalid WEB_ADMIN_TOKEN")

    if not cfg.allowed_senders:
        logger.warning(
            "ALLOWED_SENDERS is empty! Anyone who messages your WhatsApp bot can run Antigravity."
        )

    app = FastAPI(title="Antigravity WhatsApp Control Panel")
    app.state.wa_service = service

    # --- Public Webhook & Health Routes ---

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "provider": cfg.whatsapp_provider}

    @app.get("/webhook")
    async def verify_meta_webhook(
        hub_mode: str = Query(default="", alias="hub.mode"),
        hub_verify_token: str = Query(default="", alias="hub.verify_token"),
        hub_challenge: str = Query(default="", alias="hub.challenge"),
    ) -> Response:
        if hub_mode == "subscribe" and hub_verify_token == cfg.meta_verify_token:
            return Response(content=hub_challenge, media_type="text/plain")
        raise HTTPException(status_code=403, detail="Webhook verification failed")

    @app.post("/webhook")
    async def receive_meta_webhook(request: Request, background_tasks: BackgroundTasks) -> dict[str, str]:
        raw_body = await request.body()
        sig = request.headers.get("X-Hub-Signature-256")
        if not MetaWhatsAppClient.verify_signature(raw_body, sig, cfg.meta_app_secret):
            raise HTTPException(status_code=403, detail="Invalid Meta webhook signature")

        payload = await request.json()
        for msg_id, sender, body in _extract_meta_messages(payload):
            if not dedupe.add_if_new(msg_id):
                continue
            if not _is_sender_allowed(sender, cfg):
                logger.warning("Blocked unauthorized Meta sender: %s", sender)
                continue
            background_tasks.add_task(_process_and_reply, sender, body, agy, client)

        return {"status": "accepted"}

    @app.post("/twilio/webhook")
    async def receive_twilio_webhook(request: Request, background_tasks: BackgroundTasks) -> Response:
        form = await request.form()
        params = {k: str(v) for k, v in form.items()}
        sig = request.headers.get("X-Twilio-Signature")
        if not TwilioWhatsAppClient.verify_signature(
            str(request.url), params, sig, cfg.twilio_auth_token
        ):
            raise HTTPException(status_code=403, detail="Invalid Twilio webhook signature")

        msg_id = params.get("MessageSid", "")
        sender = normalize_phone(params.get("From", ""))
        body = params.get("Body", "").strip()

        if sender and body and dedupe.add_if_new(msg_id):
            if _is_sender_allowed(sender, cfg):
                background_tasks.add_task(_process_and_reply, sender, body, agy, client)
            else:
                logger.warning("Blocked unauthorized Twilio sender: %s", sender)

        return Response(content="<Response/>", media_type="application/xml")

    # --- Web Control Panel API ---

    @app.get("/api/status", dependencies=[Depends(require_admin)])
    async def api_status() -> dict[str, Any]:
        return {
            **service.status_snapshot(),
            "webhook_provider": cfg.whatsapp_provider,
            "allowed_senders": sorted(cfg.allowed_senders),
            "agy_mode": cfg.agy_mode,
            "agy_workdir": str(cfg.agy_workdir),
            "recent_activity": list(bus.recent_activity),
            "recent_logs": list(bus.recent_logs),
        }

    @app.get("/api/events", dependencies=[Depends(require_admin)])
    async def api_events() -> StreamingResponse:
        async def _stream() -> Any:
            yield f"event: status\ndata: {json.dumps(service.status_snapshot())}\n\n"
            async for item in bus.subscribe(heartbeat_seconds=15.0):
                if item is None:
                    yield ": keepalive\n\n"
                else:
                    yield f"event: {item['type']}\ndata: {json.dumps(item)}\n\n"

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/whatsapp/connect", dependencies=[Depends(require_admin)])
    async def api_connect() -> dict[str, Any]:
        return service.connect()

    @app.post("/api/whatsapp/disconnect", dependencies=[Depends(require_admin)])
    async def api_disconnect() -> dict[str, Any]:
        return service.disconnect()

    @app.post("/api/local-bridge/toggle", dependencies=[Depends(require_admin)])
    async def api_toggle_bridge(body: ToggleBody) -> dict[str, Any]:
        service.bridge_enabled = body.enabled
        service._emit_status()
        return service.status_snapshot()

    @app.post("/api/collator/toggle", dependencies=[Depends(require_admin)])
    async def api_toggle_collator(body: ToggleBody) -> dict[str, Any]:
        service.collator_enabled = body.enabled
        service._emit_status()
        return service.status_snapshot()

    @app.post("/api/collator/forward-metadata", dependencies=[Depends(require_admin)])
    async def api_toggle_forward_metadata(body: ToggleBody) -> dict[str, Any]:
        service.include_forward_metadata = body.enabled
        service._emit_status()
        return service.status_snapshot()

    @app.get("/api/whatsapp/groups", dependencies=[Depends(require_admin)])
    async def api_joined_groups() -> dict[str, Any]:
        try:
            groups = await asyncio.to_thread(service.get_joined_groups)
            return {"groups": [asdict(g) for g in groups]}
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/whatsapp/chats", dependencies=[Depends(require_admin)])
    async def api_existing_chats() -> dict[str, Any]:
        try:
            chats = await asyncio.to_thread(service.get_existing_chats)
            return {"chats": [asdict(c) for c in chats]}
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/whatsapp/direct/{jid}", dependencies=[Depends(require_admin)])
    async def api_direct_history(jid: str) -> dict[str, Any]:
        return {"jid": jid, "messages": service.get_direct_history(jid)}

    @app.post("/api/whatsapp/send", dependencies=[Depends(require_admin)])
    async def api_send_direct(body: DirectSendBody) -> dict[str, Any]:
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Message text cannot be empty")
        parsed = parse_receiver_input(body.target)
        if not parsed:
            raise HTTPException(status_code=400, detail="Invalid phone number or JID")
        try:
            await asyncio.to_thread(service.send_direct_message, parsed.jid, text)
            return {"sent": True, "jid": parsed.jid}
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/collator/stream/{list_name}", dependencies=[Depends(require_admin)])
    async def api_collator_stream_history(list_name: str) -> dict[str, Any]:
        gl = c_store.lists.get(list_name)
        if not gl:
            raise HTTPException(status_code=404, detail="List not found")
        group_jids = {g.jid for g in gl.groups}
        messages = [
            m
            for m in bus.recent_group_messages
            if m.get("data", {}).get("group_jid") in group_jids
        ]
        return {"list_name": list_name, "group_jids": sorted(group_jids), "messages": messages}

    @app.get("/api/collator/state", dependencies=[Depends(require_admin)])
    async def api_collator_state() -> dict[str, Any]:
        return {
            "actions": ACTION_DESCRIPTIONS,
            "lists": {
                name: {"name": gl.name, "groups": [asdict(g) for g in gl.groups]}
                for name, gl in c_store.lists.items()
            },
            "rules": [
                {
                    "id": r.id,
                    "list_name": r.list_name,
                    "enabled": r.enabled,
                    "dedupe_enabled": r.dedupe_enabled,
                    "dedupe_window_minutes": r.dedupe_window_minutes,
                    "actions": [asdict(a) for a in r.actions],
                }
                for r in c_store.rules
            ],
        }

    @app.post("/api/collator/lists", dependencies=[Depends(require_admin)])
    async def api_create_list(body: CreateListBody) -> dict[str, Any]:
        try:
            gl = c_store.create_list(body.name)
            service._emit_status()
            return {"name": gl.name, "groups": [asdict(g) for g in gl.groups]}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/collator/lists/{name}", dependencies=[Depends(require_admin)])
    async def api_delete_list(name: str) -> dict[str, bool]:
        if not c_store.delete_list(name):
            raise HTTPException(status_code=404, detail="List not found")
        service._emit_status()
        return {"deleted": True}

    @app.post("/api/collator/lists/{name}/groups", dependencies=[Depends(require_admin)])
    async def api_add_group_to_list(name: str, body: AddGroupBody) -> dict[str, Any]:
        gl = c_store.add_group_to_list(name, ChatTarget(jid=body.jid, name=body.name))
        service._emit_status()
        return {"name": gl.name, "groups": [asdict(g) for g in gl.groups]}

    @app.put("/api/collator/lists/{name}/groups", dependencies=[Depends(require_admin)])
    async def api_set_list_groups(name: str, body: SetListGroupsBody) -> dict[str, Any]:
        gl = c_store.set_list_groups(
            name, [ChatTarget(jid=g.jid, name=g.name) for g in body.groups]
        )
        service._emit_status()
        return {"name": gl.name, "groups": [asdict(g) for g in gl.groups]}

    @app.delete("/api/collator/lists/{name}/groups/{jid}", dependencies=[Depends(require_admin)])
    async def api_remove_group_from_list(name: str, jid: str) -> dict[str, bool]:
        if not c_store.remove_group_from_list(name, jid):
            raise HTTPException(status_code=404, detail="Group or list not found")
        service._emit_status()
        return {"removed": True}

    @app.post("/api/collator/rules", dependencies=[Depends(require_admin)])
    async def api_create_rule(body: CreateRuleBody) -> dict[str, Any]:
        actions: list[RuleAction] = []
        for a in body.actions:
            if a.action_type not in ACTION_DESCRIPTIONS:
                raise HTTPException(status_code=400, detail=f"Invalid action_type: {a.action_type}")
            receivers: list[ChatTarget] = []
            for r in a.receivers:
                jid = r.get("jid", "").strip()
                name = r.get("name", "").strip() or jid
                if jid:
                    parsed = parse_receiver_input(jid)
                    receivers.append(ChatTarget(jid=parsed.jid if parsed else jid, name=name))
            actions.append(
                RuleAction(
                    action_type=a.action_type,  # type: ignore[arg-type]
                    receivers=receivers,
                    emoji=a.emoji or "👍",
                    batch_minutes=max(1, a.batch_minutes),
                    agy_prompt_prefix=a.agy_prompt_prefix,
                    log_path=a.log_path or "collated_messages.jsonl",
                )
            )
        try:
            rule = c_store.add_rule(
                body.list_name,
                actions,
                dedupe_enabled=body.dedupe_enabled,
                dedupe_window_minutes=body.dedupe_window_minutes,
            )
            service._emit_status()
            return {
                "id": rule.id,
                "list_name": rule.list_name,
                "enabled": rule.enabled,
                "dedupe_enabled": rule.dedupe_enabled,
                "dedupe_window_minutes": rule.dedupe_window_minutes,
                "actions": [asdict(act) for act in rule.actions],
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.patch("/api/collator/rules/{rule_id}", dependencies=[Depends(require_admin)])
    async def api_toggle_rule(rule_id: str, body: ToggleBody) -> dict[str, Any]:
        for rule in c_store.rules:
            if rule.id == rule_id:
                rule.enabled = body.enabled
                c_store.save()
                return {"id": rule.id, "enabled": rule.enabled}
        raise HTTPException(status_code=404, detail="Rule not found")

    @app.delete("/api/collator/rules/{rule_id}", dependencies=[Depends(require_admin)])
    async def api_delete_rule(rule_id: str) -> dict[str, bool]:
        before = len(c_store.rules)
        c_store.rules = [r for r in c_store.rules if r.id != rule_id]
        if len(c_store.rules) == before:
            raise HTTPException(status_code=404, detail="Rule not found")
        c_store.save()
        service._emit_status()
        return {"deleted": True}

    @app.post("/api/export-links", dependencies=[Depends(require_admin)])
    async def api_export_links() -> dict[str, Any]:
        try:
            exported, skipped = await asyncio.to_thread(service.export_group_links, export_path)
            urls = (
                export_path.read_text(encoding="utf-8").splitlines()
                if export_path.exists()
                else []
            )
            return {
                "exported": exported,
                "skipped": skipped,
                "filename": export_path.name,
                "urls": urls,
            }
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/export-links/download", dependencies=[Depends(require_admin)])
    async def api_download_links() -> FileResponse:
        if not export_path.exists():
            raise HTTPException(status_code=404, detail="No exported group_links.txt found yet.")
        return FileResponse(export_path, media_type="text/plain", filename="group_links.txt")

    @app.get("/api/config", dependencies=[Depends(require_admin)])
    async def api_get_config() -> dict[str, Any]:
        file_vals = _read_env_file(ENV_PATH)
        out: dict[str, str] = {}
        for k in EDITABLE_ENV_KEYS:
            val = file_vals.get(k, os.getenv(k, ""))
            if k in MASKED_ENV_KEYS and val:
                out[k] = "••••" + val[-4:] if len(val) > 4 else "••••"
            else:
                out[k] = val
        return {"values": out}

    @app.post("/api/config", dependencies=[Depends(require_admin)])
    async def api_save_config(body: ConfigUpdateBody) -> dict[str, Any]:
        _write_env_file(ENV_PATH, body.values)
        return {"saved": True}

    @app.get("/api/sessions", dependencies=[Depends(require_admin)])
    async def api_get_sessions() -> dict[str, Any]:
        if not cfg.session_db_path.exists():
            return {"sessions": {}}
        try:
            return {"sessions": json.loads(cfg.session_db_path.read_text(encoding="utf-8"))}
        except (OSError, json.JSONDecodeError):
            return {"sessions": {}}

    @app.delete("/api/sessions/{sender}", dependencies=[Depends(require_admin)])
    async def api_reset_session(sender: str) -> dict[str, bool]:
        await store.update(sender, clear_conversation=True)
        return {"reset": True}

    @app.post("/api/agy/test", dependencies=[Depends(require_admin)])
    async def api_test_agy(body: AgyTestBody) -> dict[str, Any]:
        res = await agy.handle_message(body.sender, body.prompt)
        return {"reply": res.reply, "conversation_id": res.conversation_id, "ok": res.ok}

    @app.get("/api/readme")
    async def api_readme() -> dict[str, str]:
        readme_path = BASE_DIR / "README.md"
        content = readme_path.read_text(encoding="utf-8") if readme_path.exists() else "# README not found"
        return {"markdown": content}

    @app.get("/api/media/{filename}")
    async def api_get_media(filename: str) -> FileResponse:
        safe_name = Path(filename).name
        target = (service.media_dir / safe_name).resolve()
        if not str(target).startswith(str(service.media_dir.resolve())) or not target.is_file():
            raise HTTPException(status_code=404, detail="Media file not found")
        return FileResponse(target)

    # --- Call Handling API ---

    @app.get("/api/calls/config", dependencies=[Depends(require_admin)])
    async def api_get_call_config() -> dict[str, Any]:
        return {
            "config": asdict(cl_store.config),
            "builtin_replies": BUILTIN_CALL_REPLIES,
            "history": cl_store.history,
            "active_calls": list(service.active_calls.values()),
        }

    @app.post("/api/calls/config", dependencies=[Depends(require_admin)])
    async def api_save_call_config(request: Request) -> dict[str, Any]:
        body = await request.json()
        updated = cl_store.update_config(body)
        return {"config": asdict(updated)}

    @app.post("/api/calls/{call_id}/action", dependencies=[Depends(require_admin)])
    async def api_call_action(call_id: str, body: CallActionBody) -> dict[str, Any]:
        try:
            return await service.handle_call_action(
                call_id,
                body.action,
                reply_text=body.reply_text,
                forward_target=body.forward_target,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

        @app.get("/")
        async def serve_index() -> FileResponse:
            return FileResponse(WEB_DIR / "index.html")

    return app


app = create_app()

def _disable_windows_quick_edit() -> None:
    """Disable Windows Console QuickEdit Mode so clicking the terminal never freezes stdout/server."""
    if os.name != "nt":
        return
    try:
        import ctypes

        k32 = ctypes.windll.kernel32
        handle = k32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        mode = ctypes.c_uint32()
        if k32.GetConsoleMode(handle, ctypes.byref(mode)):
            new_mode = (mode.value & ~0x0040) | 0x0080  # clear ENABLE_QUICK_EDIT_MODE, set ENABLE_EXTENDED_FLAGS
            k32.SetConsoleMode(handle, new_mode)
    except Exception:
        pass


if __name__ == "__main__":
    import uvicorn

    _disable_windows_quick_edit()
    cfg = load_settings()
    host = os.getenv("HOST", "127.0.0.1")
    auto_connect = os.getenv("AUTO_CONNECT", "true").strip().lower() in {"1", "true", "yes", "on"}
    svc = getattr(app.state, "wa_service", None)
    if auto_connect and svc is not None and svc.db_path.exists():
        logger.info("Existing WhatsApp session found (%s); auto-connecting...", svc.db_path)
        svc.connect()
    uvicorn.run(app, host=host, port=cfg.port, reload=False)
