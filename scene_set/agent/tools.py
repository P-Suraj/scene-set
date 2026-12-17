"""Tools the model can call.

Each set is built for one person and one plan. The model never supplies a phone number or a
plan id, so nothing typed in a chat can make it act on someone else's answers.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any, Literal

from pydantic import BaseModel
from strands import tool

from scene_set import logic, messages
from scene_set.messages import Outgoing
from scene_set.models import IST, Answer, Availability, Member, MemberStatus, Plan
from scene_set.service import PlanRequest, PlanService
from scene_set.store import PlanStore

Tool = Callable[..., Any]


class SlotAnswer(BaseModel):
    slot_id: str
    answer: Literal["yes", "maybe", "no"]
    not_before: str | None = None


# Written out because the generated schema uses $defs, which Amazon Nova doesn't support.
RECORD_AVAILABILITY_SCHEMA = {
    "json": {
        "type": "object",
        "properties": {
            "answers": {
                "type": "array",
                "description": "One entry per option their message settles. Leave out the rest.",
                "items": {
                    "type": "object",
                    "properties": {
                        "slot_id": {
                            "type": "string",
                            "description": "Slot id exactly as listed, like 2026-12-31T19:00",
                        },
                        "answer": {"type": "string", "enum": ["yes", "maybe", "no"]},
                        "not_before": {
                            "type": "string",
                            "description": "HH:MM, only if they can come but not before this "
                            "time. Leave out otherwise.",
                        },
                    },
                    "required": ["slot_id", "answer"],
                },
            },
            "note": {
                "type": "string",
                "description": "Their preferences, replacing the earlier note. "
                "Leave out if nothing new.",
            },
        },
        "required": ["answers"],
    }
}


@dataclass
class Turn:
    """Who is speaking, and the messages to other people their turn gave rise to."""

    service: PlanService
    store: PlanStore
    clock: Callable[[], datetime]
    phone: str
    name: str
    outbox: list[Outgoing] = field(default_factory=list)


def friend_tools(turn: Turn, plan: Plan) -> list[Tool]:
    @tool
    def drop_out() -> str:
        """Record that this person can't come at all, on any date."""
        turn.service.drop_out(plan.plan_id, turn.phone)
        return "Saved: they can't come on any date."

    @tool
    def stop_reminders() -> str:
        """Stop sending this person reminders. Answers they gave still count."""
        turn.service.opt_out(plan.plan_id, turn.phone)
        return "Saved: no more reminders."

    return [_record_availability(turn, plan), drop_out, stop_reminders]


def organiser_tools(turn: Turn, plan: Plan | None) -> list[Tool]:
    if plan is None:
        return [_create_plan(turn)]

    @tool
    def check_decision() -> str:
        """Ask the app what it would do with the plan right now, and why."""
        decision = turn.service.evaluate(plan.plan_id)
        return f"{decision.action.value}: {decision.reason}"

    @tool
    def change_rules(minimum_people: int | None = None, deadline: str | None = None) -> str:
        """Change the minimum headcount, the deadline, or both, at the organiser's request.

        Args:
            minimum_people: New minimum number of people, organiser included.
            deadline: New deadline as YYYY-MM-DDTHH:MM, Indian time.
        """
        changed = turn.service.change_rules(
            plan.plan_id, minimum_people, _moment(deadline) if deadline else None
        )
        return f"Saved: minimum {changed.quorum}, deadline {changed.deadline:%d %b %H:%M}."

    @tool
    def broadcast(text: str, audience: Literal["everyone", "pending"]) -> str:
        """Send a message from the organiser to friends who joined the plan.

        Args:
            text: The message, in the organiser's words.
            audience: "everyone", or "pending" for only those who still have to answer.
        """
        targets = recipients(plan, turn.store.list_members(plan.plan_id))
        if audience == "pending":
            targets = logic.pending_members(plan, targets, turn.clock())
        note = messages.from_assistant(turn.name, f"Message from {turn.name}: {text}")
        turn.outbox += [Outgoing(member.phone, note) for member in targets]
        return f"Queued for {', '.join(member.name for member in targets) or 'nobody'}."

    @tool
    def cancel_plan() -> str:
        """Cancel the whole plan and tell everyone. Only if the organiser clearly asked."""
        targets = recipients(plan, turn.store.list_members(plan.plan_id))
        turn.service.cancel(plan.plan_id)
        note = messages.from_assistant(turn.name, messages.cancelled(plan))
        turn.outbox += [Outgoing(member.phone, note) for member in targets]
        return "Cancelled. Everyone who joined is being told."

    return [_record_availability(turn, plan), check_decision, change_rules, broadcast, cancel_plan]


def recipients(plan: Plan, members: list[Member]) -> list[Member]:
    """Friends who should hear news about the plan: everyone except those who dropped out."""
    return [
        member
        for member in members
        if member.phone != plan.organiser_phone and member.status is not MemberStatus.DECLINED
    ]


def _record_availability(turn: Turn, plan: Plan) -> Tool:
    # Without typed_input, Strands passes each SlotAnswer as a dict.
    @tool(inputSchema=RECORD_AVAILABILITY_SCHEMA, typed_input=True)
    def record_availability(answers: list[SlotAnswer], note: str | None = None) -> str:
        """Save which options work for the person you are talking to."""
        saved = {
            answer.slot_id: Availability(
                Answer(answer.answer),
                time.fromisoformat(answer.not_before) if answer.not_before else None,
            )
            for answer in answers
        }
        turn.service.record_availability(plan.plan_id, turn.phone, saved, note)
        member = turn.store.get_member(plan.plan_id, turn.phone)
        answered = member.availability if member else {}
        missing = [
            slot.label
            for slot in logic.open_slots(plan, turn.clock())
            if slot.slot_id not in answered
        ]
        return f"Saved. Still unanswered: {'; '.join(missing) or 'nothing'}."

    return record_availability


def _create_plan(turn: Turn) -> Tool:
    @tool
    def create_plan(
        title: str,
        first_date: str,
        last_date: str,
        time_of_day: str,
        friends_invited: int,
        deadline: str,
        minimum_people: int,
        must_attend: list[str],
        location: str = "",
        budget: str = "",
    ) -> str:
        """Create the plan. Call this once the organiser has given every required detail.

        Args:
            title: Short name, like "New Year dinner".
            first_date: First possible date, YYYY-MM-DD.
            last_date: Last possible date, YYYY-MM-DD.
            time_of_day: morning, lunch, afternoon, evening, night, any, or an exact HH:MM.
            friends_invited: How many friends are invited, not counting the organiser.
            deadline: When to decide by, YYYY-MM-DDTHH:MM, Indian time.
            minimum_people: Fewest people for it to happen, counting the organiser.
            must_attend: Names of people it can't happen without. Empty if none.
            location: Area or place.
            budget: Budget in the organiser's words, like "around ₹800 each".
        """
        request = PlanRequest(
            title=title,
            window_start=date.fromisoformat(first_date),
            window_end=date.fromisoformat(last_date),
            time_pref=time_of_day,
            deadline=_moment(deadline),
            quorum=minimum_people,
            expected_guests=friends_invited,
            must_attend=tuple(must_attend),
            location=location,
            budget=budget,
        )
        plan = turn.service.create_plan(turn.phone, turn.name, request)
        options = "; ".join(slot.label for slot in plan.slots)
        return f"Created with these options: {options}. The app sends the join link next."

    return create_plan


def _moment(value: str) -> datetime:
    """Parse a time from the model. Without an offset it means Indian time."""
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)
