"""DynamoDB access for the single table (key layout in docs/architecture.md)."""

from __future__ import annotations

import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from scene_set.models import (
    Answer,
    Availability,
    Member,
    MemberStatus,
    Plan,
    PlanStatus,
    Role,
    Slot,
)

DEDUPE_TTL = timedelta(days=2)
CHAT_TTL = timedelta(days=30)

Item = dict[str, Any]


class ConflictError(Exception):
    """The item changed underneath us, or already exists."""


@dataclass(frozen=True)
class ChatTurn:
    """One message in a person's chat with the agent. `role` is "user" or "assistant"."""

    role: str
    text: str


@dataclass(frozen=True)
class Event:
    """One entry in a plan's audit log."""

    at: datetime
    kind: str
    detail: str


class PlanStore:
    def __init__(self, table: Any) -> None:
        """`table` is a boto3 DynamoDB Table resource."""
        self._table = table

    # --- Plans ---------------------------------------------------------------------------

    def create_plan(self, plan: Plan, organiser: Member) -> None:
        """Write the plan, its join code and the organiser in one transaction."""
        new = "attribute_not_exists(PK)"
        join = {"PK": f"JOIN#{plan.join_code}", "SK": "META", "plan_id": plan.plan_id}
        self._transact(
            [
                self._put(_plan_to_item(plan), new),
                self._put(join, new),
                self._put(_member_to_item(plan.plan_id, organiser), new),
                self._put(_active_item(organiser.phone, plan.plan_id)),
            ]
        )

    def get_plan(self, plan_id: str) -> Plan | None:
        item = self._get(f"PLAN#{plan_id}", "META")
        return _plan_from_item(item) if item else None

    def open_plan_ids(self) -> list[str]:
        """Plans still collecting answers, for the scheduled sweep.

        A scan is fine at hackathon scale; a sparse index on status would replace it later.
        """
        waiting = [PlanStatus.COLLECTING.value, PlanStatus.REOPENED.value]
        arguments: Item = {
            "FilterExpression": Attr("SK").eq("META")
            & Attr("PK").begins_with("PLAN#")
            & Attr("status").is_in(waiting),
            "ProjectionExpression": "plan_id",
        }
        found: list[str] = []
        while True:
            page = self._table.scan(**arguments)
            found += [str(item["plan_id"]) for item in page["Items"]]
            if "LastEvaluatedKey" not in page:
                return found
            arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def plan_id_for_code(self, join_code: str) -> str | None:
        item = self._get(f"JOIN#{join_code}", "META")
        return str(item["plan_id"]) if item else None

    def active_plan_id(self, phone: str) -> str | None:
        item = self._get(f"PHONE#{phone}", "ACTIVE")
        return str(item["plan_id"]) if item else None

    def lock_plan(self, plan_id: str, slot_id: str) -> None:
        """Lock once. A concurrent second attempt raises ConflictError."""
        self._update(
            f"PLAN#{plan_id}",
            "META",
            "SET #status = :locked, locked_slot = :slot",
            "#status IN (:collecting, :reopened)",
            {
                ":locked": PlanStatus.LOCKED.value,
                ":slot": slot_id,
                ":collecting": PlanStatus.COLLECTING.value,
                ":reopened": PlanStatus.REOPENED.value,
            },
            {"#status": "status"},
        )

    def reopen_plan(self, plan_id: str) -> None:
        self._update(
            f"PLAN#{plan_id}",
            "META",
            "SET #status = :reopened REMOVE locked_slot",
            "#status = :locked",
            {":reopened": PlanStatus.REOPENED.value, ":locked": PlanStatus.LOCKED.value},
            {"#status": "status"},
        )

    def cancel_plan(self, plan_id: str) -> None:
        self._update(
            f"PLAN#{plan_id}",
            "META",
            "SET #status = :cancelled REMOVE locked_slot",
            "attribute_exists(PK)",
            {":cancelled": PlanStatus.CANCELLED.value},
            {"#status": "status"},
        )

    def change_rules(self, plan_id: str, quorum: int, deadline: datetime) -> None:
        """Change the minimum headcount and deadline of a plan that isn't locked."""
        self._update(
            f"PLAN#{plan_id}",
            "META",
            "SET #quorum = :quorum, deadline = :deadline",
            "#status IN (:collecting, :reopened)",
            {
                ":quorum": quorum,
                ":deadline": deadline.isoformat(),
                ":collecting": PlanStatus.COLLECTING.value,
                ":reopened": PlanStatus.REOPENED.value,
            },
            {"#status": "status", "#quorum": "quorum"},
        )

    def add_compromise_slot(self, plan_id: str, slot: Slot) -> None:
        """Append the plan's one compromise slot."""
        self._update(
            f"PLAN#{plan_id}",
            "META",
            "SET slots = list_append(slots, :slot), compromise_slot = :id",
            "attribute_exists(PK) AND attribute_not_exists(compromise_slot)",
            {":slot": [_slot_to_item(slot)], ":id": slot.slot_id},
        )

    # --- Members -------------------------------------------------------------------------

    def add_member(self, plan_id: str, member: Member) -> None:
        """Add a member and make this their active plan. Raises ConflictError if present."""
        self._transact(
            [
                self._put(_member_to_item(plan_id, member), "attribute_not_exists(PK)"),
                self._put(_active_item(member.phone, plan_id)),
            ]
        )

    def get_member(self, plan_id: str, phone: str) -> Member | None:
        item = self._get(f"PLAN#{plan_id}", f"MEMBER#{phone}")
        return _member_from_item(item) if item else None

    def list_members(self, plan_id: str) -> list[Member]:
        return [_member_from_item(item) for item in self._query(plan_id, "MEMBER#")]

    def save_answers(
        self,
        plan_id: str,
        phone: str,
        answers: Mapping[str, Availability],
        status: MemberStatus,
        note: str | None = None,
    ) -> None:
        """Update only the given slots, so concurrent writers don't erase each other."""
        sets = ["#status = :status"]
        names = {"#status": "status"}
        values: Item = {":status": status.value}
        for index, (slot_id, availability) in enumerate(answers.items()):
            sets.append(f"availability.#slot{index} = :answer{index}")
            names[f"#slot{index}"] = slot_id
            values[f":answer{index}"] = _availability_to_item(availability)
        if note is not None:
            sets.append("note = :note")
            values[":note"] = note
        self._update_member(plan_id, phone, "SET " + ", ".join(sets), values, names)

    def set_member_status(self, plan_id: str, phone: str, status: MemberStatus) -> None:
        self.save_answers(plan_id, phone, {}, status)

    def record_inbound(self, plan_id: str, phone: str, at: datetime) -> None:
        self._update_member(plan_id, phone, "SET last_inbound_at = :at", {":at": at.isoformat()})

    def record_nudge(self, plan_id: str, phone: str, at: datetime) -> None:
        self._update_member(
            plan_id,
            phone,
            "SET last_nudge_at = :at ADD nudge_count :one",
            {":at": at.isoformat(), ":one": 1},
        )

    # --- Chat history --------------------------------------------------------------------

    def append_chat(self, phone: str, turns: Iterable[ChatTurn], now: datetime) -> None:
        """Append atomically: another person's worker may be sending to this phone too."""
        self._table.update_item(
            Key={"PK": f"PHONE#{phone}", "SK": "CHAT"},
            UpdateExpression=(
                "SET turns = list_append(if_not_exists(turns, :none), :turns), expires_at = :ttl"
            ),
            ExpressionAttributeValues={
                ":none": [],
                ":turns": [{"role": turn.role, "text": turn.text} for turn in turns],
                ":ttl": int((now + CHAT_TTL).timestamp()),
            },
        )

    def recent_chat(self, phone: str, limit: int) -> list[ChatTurn]:
        item = self._get(f"PHONE#{phone}", "CHAT")
        turns = item["turns"][-limit:] if item else []
        return [ChatTurn(turn["role"], turn["text"]) for turn in turns]

    def clear_chat(self, phone: str) -> None:
        self._table.delete_item(Key={"PK": f"PHONE#{phone}", "SK": "CHAT"})

    # --- Dedupe and audit log ------------------------------------------------------------

    def claim_message(self, message_id: str, now: datetime) -> bool:
        """True the first time a WhatsApp message id is seen, False on redelivery."""
        item = {
            "PK": f"MSG#{message_id}",
            "SK": "META",
            "expires_at": int((now + DEDUPE_TTL).timestamp()),
        }
        try:
            self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
        except ClientError as error:
            if _is_condition_failure(error):
                return False
            raise
        return True

    def log_event(self, plan_id: str, event: Event) -> None:
        # The suffix keeps two events in the same microsecond from overwriting each other.
        sort_key = f"EVENT#{event.at.isoformat(timespec='microseconds')}#{secrets.token_hex(3)}"
        self._table.put_item(
            Item={
                "PK": f"PLAN#{plan_id}",
                "SK": sort_key,
                "at": event.at.isoformat(),
                "kind": event.kind,
                "detail": event.detail,
            }
        )

    def list_events(self, plan_id: str) -> list[Event]:
        return [
            Event(datetime.fromisoformat(item["at"]), item["kind"], item["detail"])
            for item in self._query(plan_id, "EVENT#")
        ]

    # --- DynamoDB plumbing ---------------------------------------------------------------

    def _get(self, pk: str, sk: str) -> Item | None:
        response = self._table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=True)
        item: Item | None = response.get("Item")
        return item

    def _query(self, plan_id: str, prefix: str) -> Iterable[Item]:
        condition = Key("PK").eq(f"PLAN#{plan_id}") & Key("SK").begins_with(prefix)
        arguments: Item = {"KeyConditionExpression": condition, "ConsistentRead": True}
        while True:
            page = self._table.query(**arguments)
            yield from page["Items"]
            if "LastEvaluatedKey" not in page:
                return
            arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def _update_member(
        self,
        plan_id: str,
        phone: str,
        expression: str,
        values: Item,
        names: dict[str, str] | None = None,
    ) -> None:
        self._update(
            f"PLAN#{plan_id}", f"MEMBER#{phone}", expression, "attribute_exists(PK)", values, names
        )

    def _update(
        self,
        pk: str,
        sk: str,
        expression: str,
        condition: str,
        values: Item,
        names: dict[str, str] | None = None,
    ) -> None:
        arguments: Item = {
            "Key": {"PK": pk, "SK": sk},
            "UpdateExpression": expression,
            "ConditionExpression": condition,
            "ExpressionAttributeValues": values,
        }
        if names:
            arguments["ExpressionAttributeNames"] = names
        try:
            self._table.update_item(**arguments)
        except ClientError as error:
            if _is_condition_failure(error):
                raise ConflictError("The item is missing or already changed state") from error
            raise

    def _put(self, item: Item, condition: str | None = None) -> Item:
        put: Item = {"TableName": self._table.name, "Item": item}
        if condition:
            put["ConditionExpression"] = condition
        return {"Put": put}

    def _transact(self, operations: list[Item]) -> None:
        try:
            self._table.meta.client.transact_write_items(TransactItems=operations)
        except ClientError as error:
            reasons = error.response.get("CancellationReasons", [])
            if any(reason.get("Code") == "ConditionalCheckFailed" for reason in reasons):
                raise ConflictError("Item already exists") from error
            raise


def _is_condition_failure(error: ClientError) -> bool:
    return bool(error.response["Error"]["Code"] == "ConditionalCheckFailedException")


# --- Item mapping ------------------------------------------------------------------------


def _active_item(phone: str, plan_id: str) -> Item:
    return {"PK": f"PHONE#{phone}", "SK": "ACTIVE", "plan_id": plan_id}


def _without_none(item: Item) -> Item:
    return {key: value for key, value in item.items() if value is not None}


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def _parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _slot_to_item(slot: Slot) -> Item:
    return _without_none({"start": slot.start.isoformat(), "shifted_from": slot.shifted_from})


def _availability_to_item(availability: Availability) -> Item:
    not_before = availability.not_before
    return _without_none(
        {
            "answer": availability.answer.value,
            "not_before": not_before.isoformat("minutes") if not_before else None,
        }
    )


def _availability_from_item(item: Item) -> Availability:
    not_before = item.get("not_before")
    return Availability(
        Answer(item["answer"]), time.fromisoformat(not_before) if not_before else None
    )


def _plan_to_item(plan: Plan) -> Item:
    return _without_none(
        {
            "PK": f"PLAN#{plan.plan_id}",
            "SK": "META",
            "plan_id": plan.plan_id,
            "title": plan.title,
            "organiser_phone": plan.organiser_phone,
            "slots": [_slot_to_item(slot) for slot in plan.slots],
            "deadline": plan.deadline.isoformat(),
            "quorum": plan.quorum,
            "expected_guests": plan.expected_guests,
            "join_code": plan.join_code,
            "created_at": plan.created_at.isoformat(),
            "must_attend": list(plan.must_attend),
            "location": plan.location,
            "budget": plan.budget,
            "status": plan.status.value,
            "locked_slot": plan.locked_slot,
        }
    )


def _plan_from_item(item: Item) -> Plan:
    return Plan(
        plan_id=item["plan_id"],
        title=item["title"],
        organiser_phone=item["organiser_phone"],
        slots=tuple(
            Slot(datetime.fromisoformat(slot["start"]), slot.get("shifted_from"))
            for slot in item["slots"]
        ),
        deadline=datetime.fromisoformat(item["deadline"]),
        quorum=int(item["quorum"]),
        expected_guests=int(item["expected_guests"]),
        join_code=item["join_code"],
        created_at=datetime.fromisoformat(item["created_at"]),
        must_attend=tuple(item["must_attend"]),
        location=item["location"],
        budget=item["budget"],
        status=PlanStatus(item["status"]),
        locked_slot=item.get("locked_slot"),
    )


def _member_to_item(plan_id: str, member: Member) -> Item:
    return _without_none(
        {
            "PK": f"PLAN#{plan_id}",
            "SK": f"MEMBER#{member.phone}",
            "phone": member.phone,
            "name": member.name,
            "role": member.role.value,
            "status": member.status.value,
            "joined_at": _iso(member.joined_at),
            "availability": {
                slot_id: _availability_to_item(answer)
                for slot_id, answer in member.availability.items()
            },
            "note": member.note,
            "last_inbound_at": _iso(member.last_inbound_at),
            "nudge_count": member.nudge_count,
            "last_nudge_at": _iso(member.last_nudge_at),
            "web_token": member.web_token,
        }
    )


def _member_from_item(item: Item) -> Member:
    return Member(
        phone=item["phone"],
        name=item["name"],
        role=Role(item["role"]),
        status=MemberStatus(item["status"]),
        joined_at=_parse(item.get("joined_at")),
        availability={
            slot_id: _availability_from_item(answer)
            for slot_id, answer in item["availability"].items()
        },
        note=item["note"],
        last_inbound_at=_parse(item.get("last_inbound_at")),
        nudge_count=int(item["nudge_count"]),
        last_nudge_at=_parse(item.get("last_nudge_at")),
        web_token=item["web_token"],
    )
