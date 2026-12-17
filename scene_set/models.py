"""Domain types shared by the decision logic, the store and the agent tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from enum import StrEnum

# India has no daylight saving, so a fixed offset is exact and needs no tz database.
IST = timezone(timedelta(hours=5, minutes=30), "IST")


class Answer(StrEnum):
    YES = "yes"
    MAYBE = "maybe"
    NO = "no"


class Role(StrEnum):
    ORGANISER = "organiser"
    FRIEND = "friend"


class MemberStatus(StrEnum):
    INVITED = "invited"
    JOINED = "joined"
    REPLIED = "replied"
    DECLINED = "declined"
    OPTED_OUT = "opted_out"


class PlanStatus(StrEnum):
    COLLECTING = "collecting"
    LOCKED = "locked"
    REOPENED = "reopened"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Slot:
    """A candidate date and time. `shifted_from` marks a compromise slot."""

    start: datetime
    shifted_from: str | None = None

    @property
    def slot_id(self) -> str:
        return self.start.astimezone(IST).strftime("%Y-%m-%dT%H:%M")

    @property
    def label(self) -> str:
        local = self.start.astimezone(IST)
        clock = local.strftime("%I:%M %p").lstrip("0")
        return f"{local:%a} {local.day} {local:%b}, {clock}"


@dataclass(frozen=True)
class Availability:
    """One person's answer for one slot.

    `not_before` captures replies like "Sunday works, but only after 7:30".
    """

    answer: Answer
    not_before: time | None = None


@dataclass(frozen=True)
class Member:
    phone: str
    name: str
    role: Role = Role.FRIEND
    status: MemberStatus = MemberStatus.JOINED
    joined_at: datetime | None = None
    availability: dict[str, Availability] = field(default_factory=dict)
    note: str = ""
    last_inbound_at: datetime | None = None
    nudge_count: int = 0
    last_nudge_at: datetime | None = None
    web_token: str = ""


@dataclass(frozen=True)
class Plan:
    plan_id: str
    title: str
    organiser_phone: str
    slots: tuple[Slot, ...]
    deadline: datetime
    quorum: int
    """Minimum confirmed headcount, organiser included."""
    expected_guests: int
    """How many friends were invited, so silence from non-joiners is visible."""
    join_code: str
    created_at: datetime
    must_attend: tuple[str, ...] = ()
    """Names (or phones) as the organiser gave them; matched to members on join."""
    location: str = ""
    budget: str = ""
    status: PlanStatus = PlanStatus.COLLECTING
    locked_slot: str | None = None

    def slot(self, slot_id: str) -> Slot:
        for slot in self.slots:
            if slot.slot_id == slot_id:
                return slot
        raise KeyError(f"Unknown slot {slot_id!r}")
