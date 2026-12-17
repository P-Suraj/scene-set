"""Use cases: load state, ask `logic` what to do, persist the result.

The agent tools call this layer. None of these methods lets a caller choose an outcome
that `logic.evaluate_plan` didn't reach.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime

from scene_set import logic
from scene_set.logic import Action, Decision, SlotScore
from scene_set.models import Answer, Availability, Member, MemberStatus, Plan, Role
from scene_set.store import ConflictError, Event, PlanStore

# No 0/O or 1/I, because people may retype a join code.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


@dataclass(frozen=True)
class PlanRequest:
    title: str
    window_start: date
    window_end: date
    time_pref: str
    deadline: datetime
    quorum: int
    expected_guests: int
    must_attend: tuple[str, ...] = ()
    location: str = ""
    budget: str = ""


@dataclass(frozen=True)
class StatusSummary:
    plan: Plan
    replied: tuple[str, ...]
    pending: tuple[str, ...]
    not_joined: int
    scores: tuple[SlotScore, ...]


class PlanService:
    def __init__(self, store: PlanStore, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._clock = clock

    def create_plan(self, organiser_phone: str, organiser_name: str, request: PlanRequest) -> Plan:
        """Create a plan. Raises ValueError with a message fit for the organiser."""
        now = self._clock()
        slots = logic.generate_slots(
            request.window_start, request.window_end, request.time_pref, now
        )
        if request.expected_guests < 1:
            raise ValueError("A plan needs at least one friend.")
        if not 2 <= request.quorum <= request.expected_guests + 1:
            raise ValueError(
                f"The minimum headcount must be between 2 and {request.expected_guests + 1}, "
                "organiser included."
            )
        if not now < request.deadline < slots[-1].start:
            raise ValueError("The deadline must be in the future and before the last option.")
        plan = Plan(
            plan_id=secrets.token_hex(6),
            title=request.title,
            organiser_phone=organiser_phone,
            slots=slots,
            deadline=request.deadline,
            quorum=request.quorum,
            expected_guests=request.expected_guests,
            join_code="".join(secrets.choice(CODE_ALPHABET) for _ in range(6)),
            created_at=now,
            must_attend=request.must_attend,
            location=request.location,
            budget=request.budget,
        )
        # The organiser chose the window, so they start as available for all of it.
        organiser = Member(
            phone=organiser_phone,
            name=organiser_name,
            role=Role.ORGANISER,
            status=MemberStatus.REPLIED,
            joined_at=now,
            availability={slot.slot_id: Availability(Answer.YES) for slot in slots},
            last_inbound_at=now,
            web_token=secrets.token_urlsafe(16),
        )
        self._store.create_plan(plan, organiser)
        self._log(plan.plan_id, "created", f"{plan.title}: {len(slots)} options")
        return plan

    def join(self, join_code: str, phone: str, name: str) -> Plan:
        """Add a friend by join code. Joining twice is harmless."""
        plan_id = self._store.plan_id_for_code(join_code.strip().upper())
        if plan_id is None:
            raise ValueError("That join code doesn't match a plan.")
        plan = self._plan(plan_id)
        now = self._clock()
        member = Member(
            phone=phone,
            name=name,
            joined_at=now,
            last_inbound_at=now,
            web_token=secrets.token_urlsafe(16),
        )
        try:
            self._store.add_member(plan_id, member)
        except ConflictError:
            return plan
        self._log(plan_id, "joined", name)
        return plan

    def record_availability(
        self,
        plan_id: str,
        phone: str,
        answers: Mapping[str, Availability],
        note: str | None = None,
    ) -> None:
        plan, member = self._plan(plan_id), self._member(plan_id, phone)
        for slot_id in answers:
            plan.slot(slot_id)  # rejects slot ids the model made up
        merged = {**member.availability, **answers}
        complete = all(slot.slot_id in merged for slot in logic.open_slots(plan, self._clock()))
        status = MemberStatus.REPLIED if complete else MemberStatus.JOINED
        if member.status is MemberStatus.OPTED_OUT:
            status = MemberStatus.OPTED_OUT  # answering again doesn't re-enable nudges
        self._store.save_answers(plan_id, phone, answers, status, note)
        summary = ", ".join(f"{slot}={given.answer}" for slot, given in answers.items())
        self._log(plan_id, "availability", f"{member.name}: {summary}")

    def drop_out(self, plan_id: str, phone: str) -> None:
        """The member can't come at all, whichever slot is chosen."""
        plan, member = self._plan(plan_id), self._member(plan_id, phone)
        answers = {slot.slot_id: Availability(Answer.NO) for slot in plan.slots}
        opted_out = member.status is MemberStatus.OPTED_OUT
        status = MemberStatus.OPTED_OUT if opted_out else MemberStatus.DECLINED
        self._store.save_answers(plan_id, phone, answers, status)
        self._log(plan_id, "dropped_out", member.name)

    def opt_out(self, plan_id: str, phone: str) -> None:
        """Stop nudging this member. Answers they already gave still count."""
        member = self._member(plan_id, phone)
        if member.status is MemberStatus.DECLINED:
            return  # already never nudged, and they still aren't coming
        self._store.set_member_status(plan_id, phone, MemberStatus.OPTED_OUT)
        self._log(plan_id, "opted_out", member.name)

    def evaluate(self, plan_id: str) -> Decision:
        """What should happen next. Read-only."""
        return logic.evaluate_plan(
            self._plan(plan_id), self._store.list_members(plan_id), self._clock()
        )

    def advance(self, plan_id: str) -> Decision:
        """Evaluate the plan and apply the decision.

        Raises ConflictError if another worker applied a transition first.
        """
        decision = self.evaluate(plan_id)
        if decision.action is Action.LOCK and decision.slot:
            self._store.lock_plan(plan_id, decision.slot.slot_id)
        elif decision.action is Action.REOPEN:
            self._store.reopen_plan(plan_id)
        elif decision.action is Action.PROPOSE_COMPROMISE:
            self._add_compromise(plan_id, decision)
        if decision.action is not Action.WAIT:
            self._log(plan_id, decision.action.value, decision.reason)
        return decision

    def status(self, plan_id: str) -> StatusSummary:
        plan, members, now = self._plan(plan_id), self._store.list_members(plan_id), self._clock()
        pending = {member.phone for member in logic.pending_members(plan, members, now)}
        return StatusSummary(
            plan=plan,
            replied=tuple(member.name for member in members if member.phone not in pending),
            pending=tuple(member.name for member in members if member.phone in pending),
            not_joined=logic.guests_not_joined(plan, members),
            scores=tuple(logic.rank_slots(plan, members, now)),
        )

    def _add_compromise(self, plan_id: str, decision: Decision) -> None:
        """Add the new slot, carrying over only the answers we can be sure of."""
        slot = decision.slot
        if slot is None or slot.shifted_from is None:
            raise ValueError("A compromise needs a shifted slot")
        self._store.add_compromise_slot(plan_id, slot)
        for member in self._store.list_members(plan_id):
            given = member.availability.get(slot.shifted_from)
            if given is None:
                continue
            if given.not_before or given.answer is Answer.NO:
                answer = logic.answer_at(member, slot.shifted_from, slot.start) or Answer.NO
                self._store.save_answers(
                    plan_id, member.phone, {slot.slot_id: Availability(answer)}, member.status
                )
            elif member.status is MemberStatus.REPLIED:
                # They agreed to the earlier time, so the new one still has to be asked.
                self._store.set_member_status(plan_id, member.phone, MemberStatus.JOINED)

    def _plan(self, plan_id: str) -> Plan:
        plan = self._store.get_plan(plan_id)
        if plan is None:
            raise KeyError(f"Unknown plan {plan_id!r}")
        return plan

    def _member(self, plan_id: str, phone: str) -> Member:
        member = self._store.get_member(plan_id, phone)
        if member is None:
            raise KeyError("That person isn't part of this plan")
        return member

    def _log(self, plan_id: str, kind: str, detail: str) -> None:
        self._store.log_event(plan_id, Event(self._clock(), kind, detail))
