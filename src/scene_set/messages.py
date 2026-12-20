"""Fixed-wording messages.

Anything that states a final date, place or guest list is written here rather than by the
model, so the facts are always exactly what the code decided.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from scene_set.models import Member, Plan, Slot

FALLBACK = "Sorry, I didn't quite get that. Could you say it another way?"
OPTED_OUT = (
    "Done, no more reminders from me. Your answers still count, and you can message me "
    "here any time."
)


@dataclass(frozen=True)
class Outgoing:
    """A message waiting to be sent."""

    phone: str
    text: str


def from_assistant(organiser_name: str, text: str) -> str:
    """Label a message to a friend, so nobody mistakes the agent for a person."""
    return f"🤖 _{organiser_name}'s plan assistant_\n{text}"


def join_link(plan: Plan, bot_number: str) -> str:
    return (
        f"Here's the link for *{plan.title}*. Drop it in your group chat:\n"
        f"https://wa.me/{bot_number}?text=JOIN-{plan.join_code}"
    )


def welcome(plan: Plan, name: str, organiser_name: str) -> str:
    details = ", ".join(part for part in (plan.location, plan.budget) if part)
    intro = f"Hi {name}! 👋 I'm helping {organiser_name} plan *{plan.title}*"
    intro += f" ({details})." if details else "."
    if plan.locked_slot:
        return f"{intro}\nIt's on for *{plan.slot(plan.locked_slot).label}*. Can you make it?"
    options = "\n".join(f"• {slot.label}" for slot in plan.slots)
    return (
        f"{intro}\nWhich of these work for you?\n{options}\n"
        'Just reply normally, like "first one works, second only after 8". '
        'Send "stop" any time to turn off reminders.'
    )


def nudge(plan: Plan, member: Member, open_slots: Sequence[Slot], final: bool) -> str:
    missing = [slot for slot in open_slots if slot.slot_id not in member.availability]
    options = "\n".join(f"• {slot.label}" for slot in missing)
    opening = (
        f"Last call for *{plan.title}*, {member.name}! I'm picking the date soon."
        if final
        else f"Hi {member.name}, quick reminder about *{plan.title}*."
    )
    return f"{opening}\nCan you make any of these?\n{options}\nA quick yes, no or maybe is enough."


def compromise(slot: Slot, original: Slot, could_come: int) -> str:
    return (
        f"Quick one: moving {original.label} to *{slot.label}* could work for "
        f"{could_come} people. Does the later start work for you?"
    )


def locked(plan: Plan, slot: Slot, coming: Sequence[str], moved: bool) -> str:
    where = f"\n📍 {plan.location}" if plan.location else ""
    budget = f"\n💸 {plan.budget}" if plan.budget else ""
    opening = f"Change of plan! *{plan.title}* moves to" if moved else f"*{plan.title}* is on! 🎉"
    return (
        f"{opening}\n📅 *{slot.label}*{where}{budget}\n"
        f"👥 Coming: {', '.join(coming)}\nReply here if anything changes."
    )


def still_on(plan: Plan, slot: Slot, dropped: Sequence[str], coming: Sequence[str]) -> str:
    return (
        f"Small update: {', '.join(dropped)} can't make it, but *{plan.title}* is still on for "
        f"*{slot.label}*.\n👥 Coming: {', '.join(coming)}"
    )


def reopened(plan: Plan) -> str:
    return (
        f"The date we had for *{plan.title}* doesn't work any more, so I'm checking the other "
        "options. If any of your answers have changed, just tell me."
    )


def needs_organiser(reason: str) -> str:
    return (
        f"I need your call on this one. {reason}\n"
        "You can lower the minimum headcount, push the deadline, or cancel. What should I do?"
    )


def cancelled(plan: Plan) -> str:
    return f"*{plan.title}* has been cancelled. Nothing more to do, thanks for replying!"


def names(members: Sequence[Member], phones: Collection[str]) -> list[str]:
    return [member.name for member in members if member.phone in phones]
