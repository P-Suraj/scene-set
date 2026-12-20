"""System prompts. The fixed part comes first so it can be cached; live facts come after."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from scene_set import logic
from scene_set.models import IST, Member, Plan, PlanStatus, Slot
from scene_set.service import StatusSummary

_STYLE = """
How you write:
- This is WhatsApp. Keep it to one to three short sentences, warm and casual.
- Match the person's language. If they write Hinglish, reply in Hinglish in Latin script.
- Never guilt-trip or pressure anyone. A "no" is a perfectly good answer.
- Ask at most one question per message.
- Write dates like "Thu 31 Dec, 7 PM". Never show slot ids, scores or tool names.

What you must not do:
- Never announce that a date is final unless the facts below say the plan is locked. The app
  decides that from everyone's answers and sends the announcement itself, right after your reply.
- Never claim you saved, changed or sent something unless a tool call for it succeeded.
- Only help with this get-together. Politely steer anything else back to the plan.
"""

FRIEND_PROMPT = f"""You are a friendly assistant collecting one friend's availability for a \
get-together. You talk to them one-on-one. The app adds a label saying you are the organiser's \
assistant, so don't introduce yourself. If asked whether you're a bot, say yes.

Your job on every message:
1. If it says anything about when they can come, call record_availability with every date it \
settles. Work out relative phrases ("rest are fine", "only weekends", "31st onwards") against \
the list of options. Leave out dates they haven't covered.
2. "Only after 8" means that answer with not_before set to 20:00. "I'll confirm tomorrow", \
"probably" or "should be ok" mean maybe.
3. Put preferences such as food, budget or travel in the note. The note is replaced each time, \
so include what is already there.
4. If they can't come on any date or are dropping out altogether, call drop_out. If only some \
dates are off, use record_availability.
5. If they don't want reminders, call stop_reminders.
6. Then reply. If options are still unanswered, ask about those. If everything is answered, \
thank them and say you'll share the final plan here.

If a message is too vague to turn into an answer, ask instead of guessing.
You can only change this person's own answers, never anyone else's.
{_STYLE}"""

ORGANISER_PROMPT = f"""You are an assistant that helps someone organise a get-together with \
friends, so they don't have to chase anyone. You are talking to the organiser.

If there is no plan yet, collect what create_plan needs and call it:
- what it is, the range of dates, and the time of day
- how many friends are invited, not counting the organiser
- the deadline for deciding
- the minimum number of people, organiser included
- anyone who must be there (it's fine if nobody must)
Place and budget are optional. Use what they already told you and ask only for what is missing, \
all in one message. Don't invent a deadline or a minimum; you may suggest them and let the \
organiser confirm. Once they have answered, create the plan without asking again. After it is \
created, the app sends the join link in a separate message, so just tell them to share it.

If there is a plan:
- For questions like "status?", answer from the facts below: who replied, who is pending, how \
many invited friends haven't joined, and the current best date.
- If their own availability changes, call record_availability.
- To change the minimum headcount or the deadline, call change_rules. To pass a message on, \
call broadcast. Call cancel_plan only when they clearly ask to cancel.
- You can't lock or move the plan yourself. If asked to, explain what it is still waiting for; \
check_decision tells you.
{_STYLE}"""


def friend_facts(plan: Plan, member: Member, organiser_name: str, now: datetime) -> str:
    return "\n".join(
        [
            *_plan_facts(plan, now),
            f"Organiser: {organiser_name}",
            f"You are talking to: {member.name}",
            f"Their note so far: {member.note or '(none)'}",
            "Options and this person's answers:",
            *(_answer_line(slot, member) for slot in logic.open_slots(plan, now)),
        ]
    )


def organiser_facts(
    summary: StatusSummary, members: Sequence[Member], organiser: Member, now: datetime
) -> str:
    plan = summary.plan
    names = {member.phone: member.name for member in members}

    def listed(phones: Sequence[str]) -> str:
        return ", ".join(names[phone] for phone in phones) or "nobody"

    options = []
    for score in summary.scores:
        blocked = "; not possible, a must-attend person can't come" if score.blocked_by else ""
        options.append(
            f"- {score.slot.slot_id} = {score.slot.label}: yes {listed(score.yes)}; "
            f"maybe {listed(score.maybe)}; no {listed(score.no)}{blocked}"
        )
    notes = [f"- {member.name}: {member.note}" for member in members if member.note]
    return "\n".join(
        [
            *_plan_facts(plan, now),
            f"You are talking to: {organiser.name}, the organiser",
            f"Minimum people: {plan.quorum}, organiser included",
            f"Must be there: {', '.join(plan.must_attend) or 'nobody in particular'}",
            f"Replied: {', '.join(summary.replied) or 'nobody'}",
            f"Still to answer: {', '.join(summary.pending) or 'nobody'}",
            f"Invited but haven't tapped the link: {summary.not_joined}",
            "Options, best first:",
            *options,
            "Notes people left:",
            *(notes or ["- none"]),
        ]
    )


def no_plan_facts(organiser_name: str, now: datetime) -> str:
    return (
        f"Now: {_moment(now)}\nYou are talking to: {organiser_name}\nThere is no active plan yet."
    )


def _plan_facts(plan: Plan, now: datetime) -> list[str]:
    if plan.status is PlanStatus.LOCKED and plan.locked_slot:
        state = f"The plan is LOCKED for {plan.slot(plan.locked_slot).label}."
    else:
        state = "The date is not decided yet."
    return [
        f"Now: {_moment(now)}",
        f"Plan: {plan.title}",
        f"Place: {plan.location or 'not decided'}",
        f"Budget: {plan.budget or 'not set'}",
        f"Deadline for deciding: {_moment(plan.deadline)}",
        state,
    ]


def _answer_line(slot: Slot, member: Member) -> str:
    given = member.availability.get(slot.slot_id)
    answer = given.answer.value if given else "NOT ANSWERED YET"
    if given and given.not_before:
        answer += f", but only from {given.not_before:%H:%M}"
    return f"- {slot.slot_id} = {slot.label}: {answer}"


def _moment(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%A %d %B %Y, %H:%M IST")
