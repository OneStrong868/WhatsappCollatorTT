"""WhatsApp Cloud API and Twilio WhatsApp outbound clients and signature verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
from abc import ABC, abstractmethod

import httpx

from config import Settings


def split_message(text: str, max_len: int) -> list[str]:
    """Split a long message into chunks of at most `max_len` characters."""
    cleaned = text.strip()
    if not cleaned:
        return ["(empty response)"]
    if len(cleaned) <= max_len:
        return [cleaned]

    chunks: list[str] = []
    remaining = cleaned
    while len(remaining) > max_len:
        split_at = remaining.rfind("\n", 0, max_len)
        if split_at <= 0:
            split_at = remaining.rfind(" ", 0, max_len)
        if split_at <= 0:
            split_at = max_len
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


class WhatsAppClient(ABC):
    """Abstract WhatsApp messaging client."""

    @abstractmethod
    async def send_text(self, recipient: str, text: str) -> None:
        """Send a text message (chunked if necessary) to `recipient`."""


class MetaWhatsAppClient(WhatsAppClient):
    """Official Meta WhatsApp Business Cloud API client."""

    MAX_CHARS = 4096

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @staticmethod
    def verify_signature(body: bytes, signature_header: str | None, app_secret: str) -> bool:
        """Verify `X-Hub-Signature-256` from Meta webhooks."""
        if not app_secret:
            return True
        if not signature_header or not signature_header.startswith("sha256="):
            return False
        expected = hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        received = signature_header.removeprefix("sha256=")
        return hmac.compare_digest(expected, received)

    async def send_text(self, recipient: str, text: str) -> None:
        if not self._settings.meta_access_token or not self._settings.meta_phone_number_id:
            raise RuntimeError("META_ACCESS_TOKEN and META_PHONE_NUMBER_ID must be configured.")

        url = (
            f"https://graph.facebook.com/{self._settings.meta_api_version}/"
            f"{self._settings.meta_phone_number_id}/messages"
        )
        headers = {
            "Authorization": f"Bearer {self._settings.meta_access_token}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            for chunk in split_message(text, self.MAX_CHARS):
                payload = {
                    "messaging_product": "whatsapp",
                    "to": recipient,
                    "type": "text",
                    "text": {"body": chunk},
                }
                resp = await client.post(url, headers=headers, json=payload)
                resp.raise_for_status()


class TwilioWhatsAppClient(WhatsAppClient):
    """Twilio WhatsApp REST API client."""

    MAX_CHARS = 1600

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @staticmethod
    def verify_signature(
        url: str,
        form_params: dict[str, str],
        signature_header: str | None,
        auth_token: str,
    ) -> bool:
        """Verify `X-Twilio-Signature` HMAC-SHA1."""
        if not auth_token:
            return True
        if not signature_header:
            return False
        data = url + "".join(f"{k}{form_params[k]}" for k in sorted(form_params))
        digest = hmac.new(auth_token.encode("utf-8"), data.encode("utf-8"), hashlib.sha1).digest()
        expected = base64.b64encode(digest).decode("ascii")
        return hmac.compare_digest(expected, signature_header)

    async def send_text(self, recipient: str, text: str) -> None:
        sid = self._settings.twilio_account_sid
        token = self._settings.twilio_auth_token
        if not sid or not token:
            raise RuntimeError("TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN must be configured.")

        to_number = recipient if recipient.startswith("whatsapp:") else f"whatsapp:+{recipient}"
        url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
        async with httpx.AsyncClient(timeout=30.0, auth=(sid, token)) as client:
            for chunk in split_message(text, self.MAX_CHARS):
                resp = await client.post(
                    url,
                    data={
                        "From": self._settings.twilio_whatsapp_from,
                        "To": to_number,
                        "Body": chunk,
                    },
                )
                resp.raise_for_status()


def build_whatsapp_client(settings: Settings) -> WhatsAppClient:
    """Instantiate the configured WhatsApp provider client."""
    if settings.whatsapp_provider == "twilio":
        return TwilioWhatsAppClient(settings)
    return MetaWhatsAppClient(settings)
