from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import boto3
import pytest

from scene_set import handlers
from scene_set.store import PlanStore

BODY = json.dumps(
    {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.1",
                                    "from": "9199",
                                    "type": "text",
                                    "text": {"body": "hi"},
                                }
                            ],
                            "contacts": [{"wa_id": "9199", "profile": {"name": "Asha"}}],
                        }
                    }
                ]
            }
        ]
    }
)


def event(method: str, **extra: Any) -> dict[str, Any]:
    return {"requestContext": {"http": {"method": method}}, **extra}


def signed_post(body: str, secret: str = "app-secret") -> dict[str, Any]:
    digest = hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
    return event("POST", body=body, headers={"X-Hub-Signature-256": f"sha256={digest}"})


@pytest.fixture
def queue(store: PlanStore, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    secrets = {"verify-token": "tok", "app-secret": "app-secret"}
    monkeypatch.setattr(handlers, "secret", lambda name: secrets[name])
    monkeypatch.setattr(handlers, "store", lambda: store)
    sqs = boto3.client("sqs", region_name="ap-south-1")
    url = sqs.create_queue(
        QueueName="in.fifo", Attributes={"FifoQueue": "true", "ContentBasedDeduplication": "false"}
    )["QueueUrl"]
    monkeypatch.setenv("QUEUE_URL", url)
    return lambda: int(
        sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"][
            "ApproximateNumberOfMessages"
        ]
    )


def test_get_handshake(queue: Any) -> None:
    query = {"hub.mode": "subscribe", "hub.verify_token": "tok", "hub.challenge": "42"}
    ok = handlers.webhook(event("GET", queryStringParameters=query), None)
    assert (ok["statusCode"], ok["body"]) == (200, "42")
    query["hub.verify_token"] = "nope"
    assert handlers.webhook(event("GET", queryStringParameters=query), None)["statusCode"] == 403


def test_bad_signature_is_rejected(queue: Any) -> None:
    assert handlers.webhook(signed_post(BODY, "wrong"), None)["statusCode"] == 401
    assert queue() == 0


def test_valid_post_is_queued_once_even_when_redelivered(queue: Any) -> None:
    assert handlers.webhook(signed_post(BODY), None)["statusCode"] == 200
    assert handlers.webhook(signed_post(BODY), None)["statusCode"] == 200
    assert queue() == 1


def test_test_numbers_are_logged_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    class FakeClient:
        def send_text(self, phone: str, text: str) -> None:
            sent.append(phone)

    monkeypatch.setattr(handlers, "whatsapp", lambda: FakeClient())
    handlers.send_all(
        [handlers.Outgoing("910000000101", "hi"), handlers.Outgoing("919812345678", "hi")]
    )
    assert sent == ["919812345678"]
