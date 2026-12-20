"""WhatsApp Cloud API: read webhook payloads, check their signature, send text messages."""

from __future__ import annotations

import hashlib
import hmac
import json
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

GRAPH_URL = "https://graph.facebook.com/v21.0"
MAX_TEXT_LENGTH = 4096


@dataclass(frozen=True)
class Incoming:
    message_id: str
    phone: str
    name: str
    text: str


def signature_valid(body: bytes, header: str | None, app_secret: str) -> bool:
    """Meta signs every webhook body with the app secret (X-Hub-Signature-256)."""
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def verify_challenge(query: Mapping[str, str], verify_token: str) -> str | None:
    """The handshake Meta does once when the webhook URL is registered."""
    if query.get("hub.mode") == "subscribe" and hmac.compare_digest(
        query.get("hub.verify_token", ""), verify_token
    ):
        return query.get("hub.challenge", "")
    return None


def parse_messages(payload: Mapping[str, Any]) -> list[Incoming]:
    """Text messages in a webhook payload. Status updates and media are ignored."""
    found: list[Incoming] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {
                contact.get("wa_id"): contact.get("profile", {}).get("name", "")
                for contact in value.get("contacts", [])
            }
            for message in value.get("messages", []):
                text = _text_of(message)
                if text is None:
                    continue
                phone = message["from"]
                found.append(Incoming(message["id"], phone, names.get(phone) or "friend", text))
    return found


def _text_of(message: Mapping[str, Any]) -> str | None:
    kind = message.get("type")
    if kind == "text":
        return str(message["text"]["body"])
    if kind == "button":  # quick-reply buttons on template messages
        return str(message["button"]["text"])
    if kind == "interactive":
        reply = message["interactive"].get("button_reply") or message["interactive"].get(
            "list_reply", {}
        )
        return str(reply.get("title", "")) or None
    return None


class WhatsAppClient:
    def __init__(self, token: str, phone_number_id: str) -> None:
        self._token = token
        self._url = f"{GRAPH_URL}/{phone_number_id}/messages"

    def send_text(self, phone: str, text: str) -> None:
        body = {
            "messaging_product": "whatsapp",
            "to": phone,
            "type": "text",
            "text": {"body": text[:MAX_TEXT_LENGTH], "preview_url": True},
        }
        request = urllib.request.Request(
            self._url,
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            response.read()
