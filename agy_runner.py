"""Async runner that forwards WhatsApp messages to the local `agy` CLI."""

from __future__ import annotations

import asyncio
import json
import shutil
from dataclasses import dataclass

from config import Settings
from session_store import SessionStore

VALID_MODES = {"auto", "accept-edits", "plan"}

HELP_TEXT = (
    "Antigravity WhatsApp Bridge Commands:\n"
    "- /new or /reset — Start a fresh conversation\n"
    "- /status — Show active conversation ID, mode, and workdir\n"
    "- /mode <auto|accept-edits|plan> — Set execution mode\n"
    "- /help — Show this help message\n"
    "Any other message is sent directly to Antigravity."
)


@dataclass(frozen=True)
class AgyResult:
    """Normalized response from running `agy` or a local slash command."""

    reply: str
    conversation_id: str | None = None
    ok: bool = True


class AgyRunner:
    """Executes `agy -p ... --output-format json` and manages sender sessions."""

    def __init__(self, settings: Settings, store: SessionStore) -> None:
        self._settings = settings
        self._store = store

    def _resolve_executable(self) -> str:
        resolved = shutil.which(self._settings.agy_executable)
        return resolved or self._settings.agy_executable

    async def handle_message(self, sender: str, text: str) -> AgyResult:
        """Handle a WhatsApp message, running slash commands or `agy` CLI."""
        prompt = text.strip()
        if not prompt:
            return AgyResult(reply="Send a text prompt or /help for commands.")

        async with self._store.lock_for(sender):
            if prompt.startswith("/"):
                handled = await self._handle_command(sender, prompt)
                if handled is not None:
                    return handled

            return await self._run_agy(sender, prompt)

    async def _handle_command(self, sender: str, prompt: str) -> AgyResult | None:
        parts = prompt.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in {"/help", "/start"}:
            return AgyResult(reply=HELP_TEXT)

        if cmd in {"/new", "/reset"}:
            sess = await self._store.update(sender, clear_conversation=True)
            return AgyResult(
                reply="Started a fresh Antigravity session. Send your next prompt!",
                conversation_id=sess.conversation_id,
            )

        if cmd == "/status":
            sess = await self._store.get(sender)
            mode = sess.mode or self._settings.agy_mode
            model = sess.model or self._settings.agy_model or "(default)"
            conv = sess.conversation_id or "(none — next message starts a new one)"
            return AgyResult(
                reply=(
                    f"Conversation: {conv}\n"
                    f"Mode: {mode}\n"
                    f"Model: {model}\n"
                    f"Workdir: {self._settings.agy_workdir}"
                ),
                conversation_id=sess.conversation_id,
            )

        if cmd == "/mode":
            if arg not in VALID_MODES:
                return AgyResult(
                    reply=f"Invalid mode '{arg}'. Choose one of: {', '.join(sorted(VALID_MODES))}",
                    ok=False,
                )
            sess = await self._store.update(sender, mode=arg)
            return AgyResult(
                reply=f"Execution mode set to: {arg}",
                conversation_id=sess.conversation_id,
            )

        return None

    async def _run_agy(self, sender: str, prompt: str) -> AgyResult:
        sess = await self._store.get(sender)
        mode = sess.mode or self._settings.agy_mode
        model = sess.model or self._settings.agy_model

        cmd = [
            self._resolve_executable(),
            "-p",
            prompt,
            "--output-format",
            "json",
            "--mode",
            mode,
        ]
        if sess.conversation_id:
            cmd.extend(["--conversation", sess.conversation_id])
        if model:
            cmd.extend(["--model", model])
        if self._settings.agy_skip_permissions:
            cmd.append("--dangerously-skip-permissions")

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(self._settings.agy_workdir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return AgyResult(
                reply=f"Error: `{self._settings.agy_executable}` was not found on PATH.",
                ok=False,
            )

        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(),
                timeout=self._settings.agy_timeout_seconds,
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return AgyResult(
                reply=f"Antigravity timed out after {self._settings.agy_timeout_seconds}s.",
                conversation_id=sess.conversation_id,
                ok=False,
            )

        stdout = stdout_b.decode("utf-8", errors="replace").strip()
        stderr = stderr_b.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0 and not stdout:
            detail = stderr or f"exit code {proc.returncode}"
            return AgyResult(
                reply=f"Antigravity error: {detail[:1000]}",
                conversation_id=sess.conversation_id,
                ok=False,
            )

        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            text_out = stdout or stderr or "(empty response)"
            return AgyResult(reply=text_out, conversation_id=sess.conversation_id, ok=proc.returncode == 0)

        new_conv_id = data.get("conversation_id") or sess.conversation_id
        if new_conv_id:
            await self._store.update(sender, conversation_id=new_conv_id)

        reply = (data.get("response") or "").strip()
        if not reply:
            reply = f"(Status: {data.get('status', 'UNKNOWN')})"

        return AgyResult(
            reply=reply,
            conversation_id=new_conv_id,
            ok=data.get("status") == "SUCCESS",
        )
