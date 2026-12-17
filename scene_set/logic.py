"""Every decision the agent makes, as pure functions.

Nothing here does I/O, reads the clock or calls a model. The LLM turns messy chat into
`Availability`; this module decides what happens next.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from scene_set.config import Timings
from scene_set.models import (
    IST,
    Answer,
    Member,
    MemberStatus,
    Plan,
    PlanStatus,
    Slot,
)

MAX_SLOTS = 7
# A locked plan stays current this long after it starts, so people can still ask about it.
EVENT_LENGTH = timedelta(hours=6)
MAX_NUDGES = 2
# A compromise may move a slot by at most this much...
MAX_SHIFT = timedelta(hours=2)
# ...and only if the slot already scores about as well as the current best.
CLOSE_SCORE_MARGIN = 1.0

ANSWER_POINTS = {Answer.YES: 1.0, Answer.MAYBE: 0.5, Answer.NO: 0.0}

TIME_PREFERENCES: dict[str, tuple[time, ...]] = {
    "morning": (time(10, 0),),
    "lunch": (time(13, 0),),
    "afternoon": (time(16, 0),),
    "evening": (time(19, 0),),
    "night": (time(20, 30),),
    "any": (time(13, 0), time(19, 0)),
}


class Action(StrEnum):
    WAIT = "wait"
    PROPOSE_COMPROMISE = "propose_compromise"
    LOCK = "lock"
    KEEP = "keep"
    REOPEN = "reopen"
    ASK_ORGANISER = "ask_organiser"


class NudgeKind(StrEnum):
    FIRST = "first"
    FINAL = "final"


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str
    slot: Slot | None = None


@dataclass(frozen=True)
class Nudge:
    kind: NudgeKind
    at: datetime


@dataclass(frozen=True)
class SlotScore:
    slot: Slot
    yes: tuple[str, ...]
    maybe: tuple[str, ...]
    no: tuple[str, ...]
    blocked_by: tuple[str, ...]
    """Must-attend members who said no. Any entry makes the slot invalid."""

    @property
    def score(self) -> float:
        points = ANSWER_POINTS
        return len(self.yes) * points[Answer.YES] + len(self.maybe) * points[Answer.MAYBE]

    @property
    def valid(self) -> bool:
        return not self.blocked_by

    def meets(self, quorum: int) -> bool:
        """Only a firm yes counts, so a plan never locks on the strength of maybes."""
        return self.valid and len(self.yes) >= quorum

    @property
    def rank(self) -> tuple[float, int, float]:
        """Sort key, best first: score, then more yes answers, then earlier start."""
        return (-self.score, -len(self.yes), self.slot.start.timestamp())


# --- Slots -------------------------------------------------------------------------------


def generate_slots(
    window_start: date, window_end: date, time_pref: str, now: datetime
) -> tuple[Slot, ...]:
    """Candidate slots for each day of the window.

    `time_pref` is a key of TIME_PREFERENCES or an exact "HH:MM" start time. Raises
    ValueError with a message the agent can relay to the organiser.
    """
    if window_end < window_start:
        raise ValueError("The window ends before it starts.")
    starts = _start_times(time_pref)
    days = (window_end - window_start).days + 1
    if days * len(starts) > MAX_SLOTS:
        raise ValueError(
            f"That gives {days * len(starts)} options; {MAX_SLOTS} is the most friends "
            "can sensibly answer. Ask for a shorter window or one time of day."
        )
    candidates = (
        Slot(datetime.combine(window_start + timedelta(days=offset), start, IST))
        for offset in range(days)
        for start in starts
    )
    slots = tuple(slot for slot in candidates if slot.start > now)
    if not slots:
        raise ValueError("Every date in that window has already passed.")
    return slots


def _start_times(time_pref: str) -> tuple[time, ...]:
    key = time_pref.strip().lower()
    if key in TIME_PREFERENCES:
        return TIME_PREFERENCES[key]
    try:
        return (datetime.strptime(key, "%H:%M").time(),)  # noqa: DTZ007 - time of day only
    except ValueError:
        options = ", ".join(TIME_PREFERENCES)
        raise ValueError(f"Time preference must be HH:MM or one of: {options}.") from None


# --- Scoring -----------------------------------------------------------------------------


def answer_at(member: Member, slot_id: str, start: datetime) -> Answer | None:
    """The member's answer for `slot_id` if it were to begin at `start`."""
    if member.status is MemberStatus.DECLINED:
        return Answer.NO
    given = member.availability.get(slot_id)
    if given is None:
        return None
    if given.not_before and start.astimezone(IST).time() < given.not_before:
        return Answer.NO
    return given.answer


def score_slot(
    slot: Slot,
    members: Iterable[Member],
    must_attend: frozenset[str] = frozenset(),
    start: datetime | None = None,
) -> SlotScore:
    """Score a slot, optionally as if it began at a different `start`."""
    buckets: dict[Answer, list[str]] = {answer: [] for answer in Answer}
    for member in members:
        answer = answer_at(member, slot.slot_id, start or slot.start)
        if answer is not None:
            buckets[answer].append(member.phone)
    return SlotScore(
        slot=slot,
        yes=tuple(buckets[Answer.YES]),
        maybe=tuple(buckets[Answer.MAYBE]),
        no=tuple(buckets[Answer.NO]),
        blocked_by=tuple(phone for phone in buckets[Answer.NO] if phone in must_attend),
    )


def rank_slots(plan: Plan, members: Sequence[Member], now: datetime) -> list[SlotScore]:
    """Scores for every slot that is still in the future, best first, invalid ones last."""
    must_attend, _ = resolve_must_attend(plan, members)
    scores = [score_slot(slot, members, must_attend) for slot in open_slots(plan, now)]
    return sorted(scores, key=lambda score: (not score.valid, score.rank))


def open_slots(plan: Plan, now: datetime) -> tuple[Slot, ...]:
    return tuple(slot for slot in plan.slots if slot.start > now)


def is_over(plan: Plan, now: datetime) -> bool:
    """True once there is nothing left to plan, so its members are free to start another."""
    if plan.status is PlanStatus.CANCELLED:
        return True
    if plan.locked_slot:
        return now > plan.slot(plan.locked_slot).start + EVENT_LENGTH
    return not open_slots(plan, now)


def resolve_must_attend(
    plan: Plan, members: Iterable[Member]
) -> tuple[frozenset[str], tuple[str, ...]]:
    """Match the organiser's must-attend names to members: (phones, names not joined yet).

    The organiser names people before anyone has joined, so phones are unknown up front.
    """
    phones: set[str] = set()
    missing: list[str] = []
    people = list(members)
    for wanted in plan.must_attend:
        matches = {member.phone for member in people if _is_same_person(wanted, member)}
        phones |= matches
        if not matches:
            missing.append(wanted)
    return frozenset(phones), tuple(missing)


def _is_same_person(wanted: str, member: Member) -> bool:
    target = wanted.strip().casefold()
    name = member.name.strip().casefold()
    return bool(target) and target in {member.phone, name, name.split(" ")[0]}


# --- Who has replied ---------------------------------------------------------------------


def has_answered(member: Member, slots: Iterable[Slot]) -> bool:
    """True once there is nothing left to ask this person."""
    if member.status in {MemberStatus.DECLINED, MemberStatus.OPTED_OUT}:
        return True
    return all(slot.slot_id in member.availability for slot in slots)


def pending_members(plan: Plan, members: Iterable[Member], now: datetime) -> list[Member]:
    slots = open_slots(plan, now)
    return [member for member in members if not has_answered(member, slots)]


def guests_not_joined(plan: Plan, members: Sequence[Member]) -> int:
    guests = sum(member.phone != plan.organiser_phone for member in members)
    return max(0, plan.expected_guests - guests)


# --- The decision ------------------------------------------------------------------------


def evaluate_plan(plan: Plan, members: Sequence[Member], now: datetime) -> Decision:
    """Decide the next step for a plan. This is the only place a plan can be locked from."""
    if plan.status is PlanStatus.CANCELLED:
        return Decision(Action.WAIT, "The plan was cancelled by the organiser.")
    if plan.status is PlanStatus.LOCKED:
        return _evaluate_locked(plan, members, now)

    ranked = rank_slots(plan, members, now)
    best = next((score for score in ranked if score.meets(plan.quorum)), None)
    deadline_reached = now >= plan.deadline

    if not deadline_reached:
        outstanding = _outstanding(plan, members, now)
        if outstanding:
            return Decision(Action.WAIT, f"Still waiting on {outstanding}.")
        compromise = find_compromise(plan, members, now, best)
        if compromise:
            return compromise

    if best:
        why = "Deadline reached" if deadline_reached else "Everyone has replied"
        return Decision(
            Action.LOCK,
            f"{why}; {best.slot.label} has {len(best.yes)} confirmed (minimum {plan.quorum}).",
            best.slot,
        )
    return _ask_organiser(plan, ranked)


def _evaluate_locked(plan: Plan, members: Sequence[Member], now: datetime) -> Decision:
    if plan.locked_slot is None:
        raise ValueError(f"Plan {plan.plan_id} is locked without a slot")
    slot = plan.slot(plan.locked_slot)
    if slot.start <= now:
        return Decision(Action.KEEP, f"{slot.label} has already started.", slot)
    must_attend, _ = resolve_must_attend(plan, members)
    score = score_slot(slot, members, must_attend)
    if score.meets(plan.quorum):
        return Decision(Action.KEEP, f"{slot.label} still has {len(score.yes)} confirmed.", slot)
    if not score.valid:
        blockers = _names(members, score.blocked_by)
        return Decision(Action.REOPEN, f"{blockers} must attend but can't make {slot.label}.")
    return Decision(
        Action.REOPEN,
        f"{slot.label} is down to {len(score.yes)} confirmed (minimum {plan.quorum}).",
    )


def _outstanding(plan: Plan, members: Sequence[Member], now: datetime) -> str:
    """Describe who we are waiting for, or an empty string if nobody."""
    parts = [member.name for member in pending_members(plan, members, now)]
    _, missing = resolve_must_attend(plan, members)
    parts += [f"{name} (must attend, not joined)" for name in missing]
    not_joined = guests_not_joined(plan, members)
    if not_joined:
        parts.append(f"{not_joined} guest(s) who haven't joined")
    return ", ".join(parts)


def _ask_organiser(plan: Plan, ranked: Sequence[SlotScore]) -> Decision:
    """No slot works. The organiser chooses; the agent never cancels by itself."""
    partial = next((score for score in ranked if score.valid and score.yes), None)
    if partial is None:
        return Decision(Action.ASK_ORGANISER, "No slot works. Suggest a new window.")
    return Decision(
        Action.ASK_ORGANISER,
        f"No slot reaches {plan.quorum} confirmed. The closest is {partial.slot.label} with "
        f"{len(partial.yes)} yes and {len(partial.maybe)} maybe.",
        partial.slot,
    )


def find_compromise(
    plan: Plan, members: Sequence[Member], now: datetime, best: SlotScore | None
) -> Decision | None:
    """Look for a slightly later start that lets more people come than the best slot does.

    Only one compromise is offered per plan, so people are not asked over and over.
    """
    if any(slot.shifted_from for slot in plan.slots):
        return None
    must_attend, _ = resolve_must_attend(plan, members)
    best_yes = len(best.yes) if best else 0
    options: list[SlotScore] = []
    for slot in open_slots(plan, now):
        current = score_slot(slot, members, must_attend)
        if best and best.score - current.score > CLOSE_SCORE_MARGIN:
            continue
        for start in _later_starts(slot, members):
            at_new_time = score_slot(slot, members, must_attend, start)
            if at_new_time.meets(plan.quorum) and len(at_new_time.yes) > best_yes:
                shifted = Slot(start, shifted_from=slot.slot_id)
                options.append(
                    SlotScore(
                        shifted,
                        at_new_time.yes,
                        at_new_time.maybe,
                        at_new_time.no,
                        at_new_time.blocked_by,
                    )
                )
    if not options:
        return None
    winner = min(options, key=lambda option: option.rank)
    versus = f"{best.slot.label} works for {best_yes}" if best else "No current slot works"
    return Decision(
        Action.PROPOSE_COMPROMISE,
        f"{versus}; {winner.slot.label} could work for {len(winner.yes)}.",
        winner.slot,
    )


def _later_starts(slot: Slot, members: Iterable[Member]) -> set[datetime]:
    """New start times people asked for on this slot, within MAX_SHIFT."""
    starts = set()
    for member in members:
        given = member.availability.get(slot.slot_id)
        if given and given.not_before and given.answer is not Answer.NO:
            start = datetime.combine(slot.start.astimezone(IST).date(), given.not_before, IST)
            if slot.start < start <= slot.start + MAX_SHIFT:
                starts.add(start)
    return starts


def _names(members: Iterable[Member], phones: Iterable[str]) -> str:
    wanted = set(phones)
    return ", ".join(member.name for member in members if member.phone in wanted)


# --- Nudges ------------------------------------------------------------------------------


def next_nudge(plan: Plan, member: Member, now: datetime, timings: Timings) -> Nudge | None:
    """When to nudge this person next, if at all. `at` is never earlier than `now`."""
    if plan.status not in {PlanStatus.COLLECTING, PlanStatus.REOPENED}:
        return None
    if now >= plan.deadline or member.nudge_count >= MAX_NUDGES:
        return None
    if member.status is MemberStatus.INVITED or has_answered(member, open_slots(plan, now)):
        return None

    final_at = _before_quiet_hours(plan.deadline - timings.final_nudge_before_deadline, timings)
    if member.last_nudge_at and member.last_nudge_at >= final_at:
        return None

    if member.nudge_count == 0:
        silent_since = member.last_inbound_at or member.joined_at or plan.created_at
        due = max(silent_since + timings.first_nudge_after, now)
        first_at = _after_quiet_hours(due, timings)
        if first_at < final_at:
            return Nudge(NudgeKind.FIRST, first_at)

    at = _after_quiet_hours(max(final_at, now), timings)
    return Nudge(NudgeKind.FINAL, at) if at < plan.deadline else None


def in_quiet_hours(moment: datetime, timings: Timings) -> bool:
    """Quiet hours run overnight, from quiet_start to quiet_end the next morning."""
    if timings.quiet_start is None:
        return False
    clock = moment.astimezone(IST).time()
    return clock >= timings.quiet_start or clock < timings.quiet_end


def _after_quiet_hours(moment: datetime, timings: Timings) -> datetime:
    """Push a moment inside quiet hours forward to the morning."""
    if not in_quiet_hours(moment, timings):
        return moment
    local = moment.astimezone(IST)
    is_evening = local.time() >= timings.quiet_end
    day = local.date() + timedelta(days=1 if is_evening else 0)
    return datetime.combine(day, timings.quiet_end, IST)


def _before_quiet_hours(moment: datetime, timings: Timings) -> datetime:
    """Pull a moment inside quiet hours back to half an hour before they began."""
    if timings.quiet_start is None or not in_quiet_hours(moment, timings):
        return moment
    local = moment.astimezone(IST)
    is_morning = local.time() < timings.quiet_end
    day = local.date() - timedelta(days=1 if is_morning else 0)
    return datetime.combine(day, timings.quiet_start, IST) - timedelta(minutes=30)
