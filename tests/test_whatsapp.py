from __future__ import annotations

import hashlib
import hmac
from typing import Any

from scene_set.whatsapp import Incoming, parse_messages, signature_valid, verify_challenge

BODY = b'{"a": 1}'


def sign(body: bytes, secret: str = "s3cret") -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def payload(
    *messages: dict[str, Any], contacts: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    value: dict[str, Any] = {"messages": list(messages), "contacts": contacts or []}
    return {"entry": [{"changes": [{"value": value}]}]}


def test_signature_valid_accepts_good_and_rejects_bad_or_missing() -> None:
    assert signature_valid(BODY, sign(BODY), "s3cret")
    assert not signature_valid(BODY, sign(BODY, "other"), "s3cret")
    assert not signature_valid(BODY, None, "s3cret")


def test_verify_challenge() -> None:
    query = {"hub.mode": "subscribe", "hub.verify_token": "tok", "hub.challenge": "123"}
    assert verify_challenge(query, "tok") == "123"
    assert verify_challenge(query, "wrong") is None


def test_text_message_gets_the_contact_name() -> None:
    message = {"id": "m1", "from": "9199", "type": "text", "text": {"body": "hi"}}
    contacts = [{"wa_id": "9199", "profile": {"name": "Asha"}}]
    assert parse_messages(payload(message, contacts=contacts)) == [
        Incoming("m1", "9199", "Asha", "hi")
    ]


def test_status_only_and_image_payloads_yield_nothing() -> None:
    statuses = {"entry": [{"changes": [{"value": {"statuses": [{"id": "x"}]}}]}]}
    assert parse_messages(statuses) == []
    image = {"id": "m2", "from": "9199", "type": "image", "image": {"id": "img"}}
    assert parse_messages(payload(image)) == []


def test_button_reply_becomes_text() -> None:
    reply = {"id": "m3", "from": "9199", "type": "interactive"}
    reply["interactive"] = {"button_reply": {"id": "b", "title": "Yes"}}
    (incoming,) = parse_messages(payload(reply))
    assert incoming.text == "Yes"
    assert incoming.name == "friend"
