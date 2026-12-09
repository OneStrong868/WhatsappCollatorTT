"""Configuration loader for the WhatsApp-to-Antigravity bridge."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def normalize_phone(raw: str) -> str:
    """Normalize a phone number or WhatsApp JID to digits only."""
    cleaned = raw.removeprefix("whatsapp:")
    return re.sub(r"\D", "", cleaned)


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Runtime configuration populated from environment variables."""

    whatsapp_provider: str
    allowed_senders: frozenset[str]

    meta_verify_token: str
    meta_access_token: str
    meta_phone_number_id: str
    meta_app_secret: str
    meta_api_version: str

    twilio_account_sid: str
    twilio_auth_token: str
    twilio_whatsapp_from: str

    agy_executable: str
    agy_workdir: Path
    agy_mode: str
    agy_model: str
    agy_skip_permissions: bool
    agy_timeout_seconds: int

    port: int
    session_db_path: Path
    media_cache_max_mb: int = 200


def load_settings(env_file: str | Path | None = None) -> Settings:
    """Load settings from `.env` and environment variables."""
    if env_file is not None:
        load_dotenv(dotenv_path=env_file, override=True)
    else:
        load_dotenv(override=False)

    raw_allowed = os.getenv("ALLOWED_SENDERS", "")
    allowed = frozenset(
        norm for item in raw_allowed.split(",") if (norm := normalize_phone(item))
    )

    workdir = Path(os.getenv("AGY_WORKDIR", ".")).expanduser().resolve()
    session_db = Path(os.getenv("SESSION_DB_PATH", "sessions.json")).expanduser()

    return Settings(
        whatsapp_provider=os.getenv("WHATSAPP_PROVIDER", "meta").strip().lower(),
        allowed_senders=allowed,
        meta_verify_token=os.getenv("META_VERIFY_TOKEN", "antigravity_verify_token"),
        meta_access_token=os.getenv("META_ACCESS_TOKEN", ""),
        meta_phone_number_id=os.getenv("META_PHONE_NUMBER_ID", ""),
        meta_app_secret=os.getenv("META_APP_SECRET", ""),
        meta_api_version=os.getenv("META_API_VERSION", "v21.0"),
        twilio_account_sid=os.getenv("TWILIO_ACCOUNT_SID", ""),
        twilio_auth_token=os.getenv("TWILIO_AUTH_TOKEN", ""),
        twilio_whatsapp_from=os.getenv("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886"),
        agy_executable=os.getenv("AGY_EXECUTABLE", "agy"),
        agy_workdir=workdir,
        agy_mode=os.getenv("AGY_MODE", "auto").strip(),
        agy_model=os.getenv("AGY_MODEL", "").strip(),
        agy_skip_permissions=_parse_bool(os.getenv("AGY_SKIP_PERMISSIONS"), False),
        agy_timeout_seconds=int(os.getenv("AGY_TIMEOUT_SECONDS", "180")),
        port=int(os.getenv("PORT", "8000")),
        session_db_path=session_db,
        media_cache_max_mb=max(1, int(os.getenv("MEDIA_CACHE_MAX_MB", "200"))),
    )
