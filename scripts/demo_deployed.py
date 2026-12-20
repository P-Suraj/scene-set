"""Drive the deployed stack end to end, without a phone.

    uv run python scripts/demo_deployed.py [--stack scene-set]

Each line of the script below is posted to the real webhook URL as a signed WhatsApp
payload, so it goes through the same Lambda, SQS queue, worker, Bedrock and DynamoDB as a real
message. The test numbers can't receive WhatsApp messages, so sending fails (and is logged);
the replies are read back from the chat history the worker saves in DynamoDB.

With the default rules provider it makes no model calls. With Bedrock, each line is one
model turn.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import secrets
import sys
import time
import urllib.request
from typing import Any

import boto3

# Indian mobile numbers never start with 0, so these can't belong to anyone. A fresh block per
# run means a rerun starts a new plan instead of finding the last one still active.
_RUN = f"{secrets.randbelow(10_000):04d}"
PEOPLE = {name: f"9100{_RUN}{index:02d}" for index, name in enumerate(("Aarav", "Priya", "Kabir"))}
SCRIPT = [
    (
        "Aarav",
        "Hi! Plan a New Year dinner with 2 friends, 30 or 31 Dec in the evening, "
        "at least 3 of us, decide by 29 Dec 6 PM. Priya must come. Near Banjara Hills.",
    ),
    ("Priya", "JOIN"),
    ("Kabir", "JOIN"),
    ("Priya", "30th works, 31st only after 8"),
    ("Kabir", "both are fine for me"),
    ("Aarav", "how's it going?"),
]
WAIT_SECONDS = 120


def stack_outputs(stack: str) -> dict[str, str]:
    described = boto3.client("cloudformation").describe_stacks(StackName=stack)
    return {o["OutputKey"]: o["OutputValue"] for o in described["Stacks"][0]["Outputs"]}


def payload(phone: str, name: str, text: str) -> dict[str, Any]:
    message = {
        "from": phone,
        "id": f"wamid.demo{secrets.token_hex(8)}",
        "timestamp": str(int(time.time())),
        "type": "text",
        "text": {"body": text},
    }
    contact = {"wa_id": phone, "profile": {"name": name}}
    value = {"messaging_product": "whatsapp", "contacts": [contact], "messages": [message]}
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": value}]}]}


def post(url: str, app_secret: str, body: bytes) -> int:
    signature = "sha256=" + hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": signature},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        return int(response.status)


def chat(table: Any, phone: str) -> list[dict[str, str]]:
    item = table.get_item(Key={"PK": f"PHONE#{phone}", "SK": "CHAT"}, ConsistentRead=True)
    turns: list[dict[str, str]] = item.get("Item", {}).get("turns", [])
    return turns


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stack", default="scene-set")
    args = parser.parse_args()

    outputs = stack_outputs(args.stack)
    table = boto3.resource("dynamodb").Table(outputs["TableName"])
    app_secret = boto3.client("ssm").get_parameter(
        Name="/scene-set/app-secret", WithDecryption=True
    )["Parameter"]["Value"]
    seen = dict.fromkeys(PEOPLE.values(), 0)
    join_code = ""

    for name, text in SCRIPT:
        phone = PEOPLE[name]
        if text == "JOIN":
            if not join_code:
                print("\nNo join link yet: the organiser's plan wasn't created. Stopping.")
                return 1
            text = f"JOIN-{join_code}"
        print(f"\n{name}: {text}")
        body = json.dumps(payload(phone, name, text)).encode()
        print(f"  webhook -> HTTP {post(outputs['WebhookUrl'], app_secret, body)}")

        deadline = time.time() + WAIT_SECONDS
        while time.time() < deadline:
            # The sender's message is saved first, then every reply; the sender always gets one.
            roles = [(t["role"], t["text"]) for t in chat(table, phone)[seen[phone] :]]
            if ("user", text) in roles and roles[-1][0] == "assistant":
                time.sleep(3)  # let the announcements to others land too
                break
            time.sleep(2)
        else:
            print("  no reply in time: check the worker logs and the dead-letter queue")
            return 1

        for who, number in PEOPLE.items():
            turns = chat(table, number)
            for turn in turns[seen[number] :]:
                if turn["role"] == "assistant":
                    print(
                        f"  -> {who}\n"
                        + "\n".join(f"    | {line}" for line in turn["text"].splitlines())
                    )
                    if match := re.search(r"JOIN-([A-Z0-9]{6})", turn["text"]):
                        join_code = match.group(1)
            seen[number] = len(turns)
    return 0


if __name__ == "__main__":
    sys.exit(main())
