"""Lambda entry points.

- `webhook`: WhatsApp calls it. It checks the signature, drops redeliveries and queues each
  message, so Meta gets its 200 within a second whatever the model is doing.
- `worker`: takes one queued message, runs the conversation and sends the replies. A failure
  leaves the message on the queue to be retried.
- `sweeper`: runs on a schedule. It locks plans at their deadline and sends nudges.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from dataclasses import asdict
from datetime import datetime
from functools import cache
from typing import Any

import boto3

from scene_set.agent.chat import ChatReply, make_agent
from scene_set.config import model_settings
from scene_set.conversation import Conversation
from scene_set.messages import Outgoing
from scene_set.models import IST
from scene_set.store import PlanStore
from scene_set.whatsapp import (
    Incoming,
    WhatsAppClient,
    parse_messages,
    signature_valid,
    verify_challenge,
)

logger = logging.getLogger()
logger.setLevel(logging.INFO)

Event = dict[str, Any]


def now() -> datetime:
    return datetime.now(IST)


# Secrets are re-read after this long, so a rotated token (Meta's test tokens last a day)
# takes effect without a redeploy.
SECRET_TTL_SECONDS = 300
_secrets: dict[str, tuple[float, str]] = {}


def secret(name: str) -> str:
    """Secrets live in SSM Parameter Store as SecureStrings, never in the template."""
    cached = _secrets.get(name)
    if cached and time.monotonic() - cached[0] < SECRET_TTL_SECONDS:
        return cached[1]
    prefix = os.environ.get("SSM_PREFIX", "/scene-set")
    response = boto3.client("ssm").get_parameter(Name=f"{prefix}/{name}", WithDecryption=True)
    value = str(response["Parameter"]["Value"])
    _secrets[name] = (time.monotonic(), value)
    return value


@cache
def store() -> PlanStore:
    return PlanStore(boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"]))


@cache
def conversation() -> Conversation:
    def log_usage(reply: ChatReply) -> None:
        logger.info("model turn: stop=%s usage=%s", reply.stop_reason, reply.usage)

    return Conversation(
        store(),
        make_agent(model_settings()),
        now,
        bot_number=os.environ["BOT_NUMBER"],
        on_reply=log_usage,
    )


def whatsapp() -> WhatsAppClient:
    return WhatsAppClient(secret("whatsapp-token"), os.environ["PHONE_NUMBER_ID"])


# Indian mobile numbers never start with 0, so "9100..." can't be a real person. The simulators
# and demo_deployed.py use this block.
TEST_NUMBER_PREFIX = "9100"


def is_test_number(phone: str) -> bool:
    return phone.startswith(TEST_NUMBER_PREFIX)


def send_all(outgoing: list[Outgoing]) -> None:
    client = whatsapp()
    for message in outgoing:
        if is_test_number(message.phone):
            logger.info("test number ...%s, not sent", message.phone[-4:])
            continue
        try:
            client.send_text(message.phone, message.text)
        except Exception:
            # One bad number (or a closed 24-hour window) shouldn't block everyone else.
            logger.exception("could not send to %s", message.phone[-4:])


# --- Webhook -------------------------------------------------------------------------------


def webhook(event: Event, context: object) -> Event:
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    if method == "GET":
        challenge = verify_challenge(
            event.get("queryStringParameters") or {}, secret("verify-token")
        )
        if challenge is None:
            logger.info("webhook GET handshake: wrong verify token, rejected with 403")
            return _response(403, "forbidden")
        logger.info("webhook GET handshake: verified")
        return _response(200, challenge)

    body = event.get("body") or ""
    raw = base64.b64decode(body) if event.get("isBase64Encoded") else body.encode()
    headers = {key.lower(): value for key, value in (event.get("headers") or {}).items()}
    if not signature_valid(raw, headers.get("x-hub-signature-256"), secret("app-secret")):
        logger.warning(
            "webhook POST: signature FAILED (header %s), %d bytes, rejected with 401",
            "present" if headers.get("x-hub-signature-256") else "missing",
            len(raw),
        )
        return _response(401, "bad signature")

    payload = json.loads(raw)
    messages = parse_messages(payload)
    queue = boto3.client("sqs")
    queued = duplicates = 0
    for message in messages:
        if not store().claim_message(message.message_id, now()):
            duplicates += 1
            continue  # Meta redelivers when it doesn't hear back quickly
        queue.send_message(
            QueueUrl=os.environ["QUEUE_URL"],
            MessageBody=json.dumps(asdict(message)),
            # One group per sender keeps each person's messages in order.
            MessageGroupId=message.phone,
            MessageDeduplicationId=message.message_id,
        )
        queued += 1
    logger.info(
        "webhook POST: signature ok, %d text message(s), %d queued, %d duplicate(s), "
        "%d status update(s), senders %s",
        len(messages),
        queued,
        duplicates,
        _status_count(payload),
        ", ".join(f"...{message.phone[-4:]}" for message in messages) or "none",
    )
    return _response(200, "ok")


def _status_count(payload: Event) -> int:
    """Delivery and read receipts, which Meta posts to the same webhook."""
    return sum(
        len(change.get("value", {}).get("statuses", []))
        for entry in payload.get("entry", [])
        for change in entry.get("changes", [])
    )


def _response(status: int, body: str) -> Event:
    return {"statusCode": status, "headers": {"Content-Type": "text/plain"}, "body": body}


# --- Worker --------------------------------------------------------------------------------


def worker(event: Event, context: object) -> None:
    for record in event["Records"]:
        message = Incoming(**json.loads(record["body"]))
        logger.info("message %s from ...%s", message.message_id, message.phone[-4:])
        send_all(conversation().handle(message.phone, message.name, message.text))


# --- Scheduled sweep -----------------------------------------------------------------------


def sweeper(event: Event, context: object) -> None:
    for plan_id in store().open_plan_ids():
        try:
            send_all(conversation().sweep(plan_id))
        except Exception:
            logger.exception("sweep failed for plan %s", plan_id)
