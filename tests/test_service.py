"""Service and store together, against an in-memory DynamoDB."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any

import pytest

from scene_set.logic import Action
from scene_set.models import IST, Answer, Availability, MemberStatus, Plan, PlanStatus
from scene_set.service import PlanRequest, PlanService
from scene_set.store import ConflictError, PlanStore

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=IST)
D30, D31 = "2026-12-30T19:00", "2026-12-31T19:00"
YES, NO = Availability(Answer.YES), Availability(Answer.NO)

REQUEST = PlanRequest(
    title="New Year dinner",
    window_start=date(2026, 12, 30),
    window_end=date(2026, 12, 31),
    time_pref="evening",
    deadline=datetime(2026, 12, 20, 20, 0, tzinfo=IST),
    quorum=2,
    expected_guests=2,
    must_attend=("Priya",),
    location="Banjara Hills",
)


@pytest.fixture
def service(store: PlanStore) -> PlanService:
    return PlanService(store, lambda: NOW)


@pytest.fixture
def plan(service: PlanService) -> Plan:
    plan = service.create_plan("org", "Aarav", REQUEST)
    service.join(plan.join_code, "priya", "Priya Rao")
    service.join(plan.join_code, "kabir", "Kabir")
    return plan


def test_plan_survives_a_round_trip(store: PlanStore, plan: Plan) -> None:
    assert store.get_plan(plan.plan_id) == plan
    assert store.active_plan_id("kabir") == plan.plan_id


def test_member_survives_a_round_trip(store: PlanStore, service: PlanService, plan: Plan) -> None:
    answer = Availability(Answer.MAYBE, time(19, 30))
    service.record_availability(plan.plan_id, "kabir", {D30: answer}, "veg only")
    member = store.get_member(plan.plan_id, "kabir")
    assert member is not None
    assert member.availability == {D30: answer}
    assert (member.note, member.status) == ("veg only", MemberStatus.JOINED)


def test_joining_twice_keeps_answers(store: PlanStore, service: PlanService, plan: Plan) -> None:
    service.record_availability(plan.plan_id, "kabir", {D30: YES, D31: YES})
    service.join(plan.join_code.lower(), "kabir", "Kabir")
    member = store.get_member(plan.plan_id, "kabir")
    assert member is not None
    assert member.status is MemberStatus.REPLIED


def test_unknown_code_and_slot_are_rejected(service: PlanService, plan: Plan) -> None:
    with pytest.raises(ValueError, match="join code"):
        service.join("NOPE99", "x", "X")
    with pytest.raises(KeyError, match="Unknown slot"):
        service.record_availability(plan.plan_id, "kabir", {"2026-12-25T19:00": YES})


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"quorum": 4}, "minimum headcount"),
        ({"quorum": 1}, "minimum headcount"),
        ({"expected_guests": 0}, "at least one friend"),
        ({"deadline": NOW - timedelta(hours=1)}, "deadline"),
        ({"deadline": datetime(2027, 1, 2, tzinfo=IST)}, "deadline"),
    ],
)
def test_bad_requests_are_rejected(
    service: PlanService, change: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        service.create_plan("org", "Aarav", replace(REQUEST, **change))


def test_lock_then_dropout_reopens_and_relocks(
    store: PlanStore, service: PlanService, plan: Plan
) -> None:
    for phone in ("priya", "kabir"):
        service.record_availability(plan.plan_id, phone, {D30: YES, D31: YES})
    assert service.advance(plan.plan_id).action is Action.LOCK
    locked = store.get_plan(plan.plan_id)
    assert locked is not None
    assert (locked.status, locked.locked_slot) == (PlanStatus.LOCKED, D30)

    service.drop_out(plan.plan_id, "kabir")
    assert service.advance(plan.plan_id).action is Action.KEEP

    service.record_availability(plan.plan_id, "priya", {D30: NO})
    assert service.advance(plan.plan_id).action is Action.REOPEN
    decision = service.advance(plan.plan_id)
    assert decision.action is Action.LOCK
    assert decision.slot is not None
    assert decision.slot.slot_id == D31


def test_only_one_worker_can_lock(store: PlanStore, plan: Plan) -> None:
    store.lock_plan(plan.plan_id, D30)
    with pytest.raises(ConflictError):
        store.lock_plan(plan.plan_id, D31)


def test_compromise_asks_only_people_whose_answer_is_unknown(
    service: PlanService, plan: Plan
) -> None:
    late = Availability(Answer.YES, time(19, 30))
    service.record_availability(plan.plan_id, "priya", {D30: YES, D31: YES})
    service.record_availability(plan.plan_id, "kabir", {D30: NO, D31: late})
    assert service.advance(plan.plan_id).action is Action.PROPOSE_COMPROMISE
    assert set(service.status(plan.plan_id).pending) == {"Aarav", "Priya Rao"}

    new_slot = "2026-12-31T19:30"
    for phone in ("org", "priya"):
        service.record_availability(plan.plan_id, phone, {new_slot: YES})
    decision = service.advance(plan.plan_id)
    assert decision.action is Action.LOCK
    assert decision.slot is not None
    assert decision.slot.slot_id == new_slot


def test_opt_out_is_sticky_and_keeps_answers(
    store: PlanStore, service: PlanService, plan: Plan
) -> None:
    service.record_availability(plan.plan_id, "kabir", {D30: YES})
    service.opt_out(plan.plan_id, "kabir")
    service.record_availability(plan.plan_id, "kabir", {D31: YES})
    member = store.get_member(plan.plan_id, "kabir")
    assert member is not None
    assert member.status is MemberStatus.OPTED_OUT
    assert set(member.availability) == {D30, D31}


def test_stop_after_dropping_out_stays_dropped_out(
    store: PlanStore, service: PlanService, plan: Plan
) -> None:
    service.drop_out(plan.plan_id, "kabir")
    service.opt_out(plan.plan_id, "kabir")
    member = store.get_member(plan.plan_id, "kabir")
    assert member is not None
    assert member.status is MemberStatus.DECLINED


def test_message_ids_are_claimed_once(store: PlanStore) -> None:
    assert store.claim_message("wamid.1", NOW)
    assert not store.claim_message("wamid.1", NOW)


def test_nudges_and_events_are_recorded(store: PlanStore, plan: Plan) -> None:
    store.record_nudge(plan.plan_id, "kabir", NOW)
    member = store.get_member(plan.plan_id, "kabir")
    assert member is not None
    assert (member.nudge_count, member.last_nudge_at) == (1, NOW)
    kinds = sorted(event.kind for event in store.list_events(plan.plan_id))
    assert kinds == ["created", "joined", "joined"]
