from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any

import pytest

from scene_set.config import DEMO_TIMINGS, STANDARD_TIMINGS, Timings
from scene_set.logic import (
    Action,
    Nudge,
    NudgeKind,
    evaluate_plan,
    generate_slots,
    in_quiet_hours,
    next_nudge,
    rank_slots,
    score_slot,
)
from scene_set.models import (
    IST,
    Answer,
    Availability,
    Member,
    MemberStatus,
    Plan,
    PlanStatus,
    Role,
    Slot,
)

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=IST)
DEADLINE = datetime(2026, 12, 20, 20, 0, tzinfo=IST)
SAT = Slot(datetime(2026, 12, 26, 19, 0, tzinfo=IST))
SUN = Slot(datetime(2026, 12, 27, 19, 0, tzinfo=IST))

Y, M, N = Answer.YES, Answer.MAYBE, Answer.NO


def person(name: str, sat: Answer | None = None, sun: Answer | None = None, **extra: Any) -> Member:
    given = {SAT.slot_id: sat, SUN.slot_id: sun}
    return Member(
        phone=name.lower(),
        name=name,
        joined_at=NOW,
        availability={key: Availability(value) for key, value in given.items() if value},
        **extra,
    )


def plan_for(members: list[Member], **changes: Any) -> Plan:
    plan = Plan(
        plan_id="p1",
        title="Dinner",
        organiser_phone=members[0].phone,
        slots=(SAT, SUN),
        deadline=DEADLINE,
        quorum=2,
        expected_guests=len(members) - 1,
        join_code="ABC234",
        created_at=NOW,
    )
    return replace(plan, **changes)


def organiser(sat: Answer = Y, sun: Answer = Y) -> Member:
    return person("Org", sat, sun, role=Role.ORGANISER)


class TestGenerateSlots:
    def test_one_evening_slot_per_day_across_new_year(self) -> None:
        slots = generate_slots(date(2026, 12, 28), date(2027, 1, 1), "evening", NOW)
        assert [slot.slot_id for slot in slots] == [
            "2026-12-28T19:00",
            "2026-12-29T19:00",
            "2026-12-30T19:00",
            "2026-12-31T19:00",
            "2027-01-01T19:00",
        ]

    def test_exact_time(self) -> None:
        (slot,) = generate_slots(date(2026, 12, 28), date(2026, 12, 28), "20:15", NOW)
        assert slot.label == "Mon 28 Dec, 8:15 PM"

    def test_skips_times_already_past(self) -> None:
        slots = generate_slots(NOW.date(), NOW.date() + timedelta(days=1), "morning", NOW)
        assert [slot.slot_id for slot in slots] == ["2026-12-19T10:00"]

    @pytest.mark.parametrize(
        ("start", "end", "pref", "message"),
        [
            (date(2026, 12, 28), date(2026, 12, 27), "evening", "ends before"),
            (date(2026, 12, 20), date(2026, 12, 31), "evening", "shorter window"),
            (date(2026, 12, 1), date(2026, 12, 2), "evening", "already passed"),
            (date(2026, 12, 28), date(2026, 12, 28), "teatime", "HH:MM"),
        ],
    )
    def test_rejects_bad_windows(self, start: date, end: date, pref: str, message: str) -> None:
        with pytest.raises(ValueError, match=message):
            generate_slots(start, end, pref, NOW)


class TestScoring:
    def test_points(self) -> None:
        score = score_slot(SAT, [person("A", Y), person("B", M), person("C", N), person("D")])
        assert score.score == 1.5
        assert (score.yes, score.maybe, score.no) == (("a",), ("b",), ("c",))

    def test_must_attend_no_makes_slot_invalid(self) -> None:
        assert not score_slot(SAT, [person("A", Y), person("B", N)], frozenset({"b"})).valid

    def test_must_attend_maybe_is_still_valid(self) -> None:
        assert score_slot(SAT, [person("B", M)], frozenset({"b"})).valid

    def test_declined_counts_as_no_everywhere(self) -> None:
        score = score_slot(SAT, [person("A", Y, status=MemberStatus.DECLINED)])
        assert score.no == ("a",)

    def test_not_before_is_a_no_until_the_start_moves(self) -> None:
        late = person("A")
        late.availability[SAT.slot_id] = Availability(Y, not_before=time(19, 30))
        assert score_slot(SAT, [late]).no == ("a",)
        later = SAT.start + timedelta(minutes=30)
        assert score_slot(SAT, [late], start=later).yes == ("a",)

    def test_tie_prefers_more_yes_answers(self) -> None:
        # Both score 1.0: Sat on two maybes, Sun on one yes.
        members = [person("A", M, Y), person("B", M, N)]
        assert rank_slots(plan_for(members), members, NOW)[0].slot == SUN

    def test_full_tie_prefers_the_earlier_date(self) -> None:
        members = [person("A", Y, Y)]
        plan = plan_for(members, slots=(SUN, SAT))
        assert rank_slots(plan, members, NOW)[0].slot == SAT

    def test_invalid_slot_ranks_last_despite_higher_score(self) -> None:
        members = [organiser(), person("A", Y, N), person("B", Y, N), person("Priya Rao", N, Y)]
        plan = plan_for(members, must_attend=("priya",))
        assert [score.slot for score in rank_slots(plan, members, NOW)] == [SUN, SAT]


class TestEvaluateCollecting:
    def test_waits_for_pending_reply(self) -> None:
        members = [organiser(), person("A", Y, Y), person("Bela", Y)]
        decision = evaluate_plan(plan_for(members), members, NOW)
        assert decision.action is Action.WAIT
        assert "Bela" in decision.reason

    def test_waits_for_guests_who_never_joined(self) -> None:
        members = [organiser(), person("A", Y, Y)]
        decision = evaluate_plan(plan_for(members, expected_guests=5), members, NOW)
        assert decision.action is Action.WAIT
        assert "4 guest(s)" in decision.reason

    def test_waits_for_must_attend_who_has_not_joined(self) -> None:
        members = [organiser(), person("A", Y, Y)]
        decision = evaluate_plan(plan_for(members, must_attend=("Priya",)), members, NOW)
        assert decision.action is Action.WAIT
        assert "Priya" in decision.reason

    def test_locks_when_everyone_replied(self) -> None:
        members = [organiser(), person("A", N, Y), person("B", Y, Y)]
        decision = evaluate_plan(plan_for(members), members, NOW)
        assert (decision.action, decision.slot) == (Action.LOCK, SUN)

    def test_opted_out_member_does_not_block_the_lock(self) -> None:
        members = [organiser(), person("A", Y, Y), person("B", status=MemberStatus.OPTED_OUT)]
        assert evaluate_plan(plan_for(members), members, NOW).action is Action.LOCK

    def test_locks_at_deadline_with_replies_missing(self) -> None:
        members = [organiser(), person("A", Y, N), person("B")]
        decision = evaluate_plan(plan_for(members), members, DEADLINE)
        assert (decision.action, decision.slot) == (Action.LOCK, SAT)

    def test_maybes_do_not_count_towards_quorum(self) -> None:
        members = [organiser(), person("A", M, N), person("B", M, N)]
        decision = evaluate_plan(plan_for(members), members, NOW)
        assert (decision.action, decision.slot) == (Action.ASK_ORGANISER, SAT)

    def test_prefers_slot_with_quorum_over_higher_score_without(self) -> None:
        # Sat scores 3.0 with one yes; Sun scores 2.0 with two.
        members = [organiser(), person("A", M, Y), *(person(name, M, N) for name in "BCD")]
        decision = evaluate_plan(plan_for(members), members, NOW)
        assert (decision.action, decision.slot) == (Action.LOCK, SUN)

    def test_deadline_without_quorum_asks_organiser_and_never_cancels(self) -> None:
        members = [organiser(), person("A")]
        decision = evaluate_plan(plan_for(members), members, DEADLINE)
        assert decision.action is Action.ASK_ORGANISER

    def test_must_attend_blocks_every_slot(self) -> None:
        members = [organiser(), person("A", Y, Y), person("Priya", N, N)]
        decision = evaluate_plan(plan_for(members, must_attend=("Priya",)), members, NOW)
        assert decision.action is Action.ASK_ORGANISER
        assert decision.slot is None

    def test_past_slots_are_never_locked(self) -> None:
        members = [organiser(), person("A", Y, Y)]
        after_sat = SAT.start + timedelta(hours=1)
        assert evaluate_plan(plan_for(members), members, after_sat).slot == SUN

    def test_cancelled_plan_stays_cancelled(self) -> None:
        members = [organiser(), person("A", Y, Y)]
        plan = plan_for(members, status=PlanStatus.CANCELLED)
        assert evaluate_plan(plan, members, DEADLINE).action is Action.WAIT


class TestCompromise:
    @staticmethod
    def members(not_before: time = time(19, 30)) -> list[Member]:
        late = person("Late", N)
        late.availability[SUN.slot_id] = Availability(Y, not_before)
        return [organiser(), person("A", Y, Y), late]

    def test_proposes_later_start_that_fits_everyone(self) -> None:
        members = self.members()
        decision = evaluate_plan(plan_for(members), members, NOW)
        assert decision.action is Action.PROPOSE_COMPROMISE
        assert decision.slot == Slot(SUN.start + timedelta(minutes=30), SUN.slot_id)
        assert "works for 2" in decision.reason
        assert "work for 3" in decision.reason

    def test_shift_must_be_small(self) -> None:
        members = self.members(time(21, 30))
        assert evaluate_plan(plan_for(members), members, NOW).action is Action.LOCK

    def test_slots_must_be_close(self) -> None:
        # Shifting Sun would fit 5 people against Sat's 4, but Sun is 2 points behind today.
        late = [replace(self.members()[2], phone=f"late{n}", name=f"Late{n}") for n in range(3)]
        members = [organiser(), person("A", Y, Y), *late]
        members += [person("B", Y, N), person("C", Y, N)]
        decision = evaluate_plan(plan_for(members), members, NOW)
        assert (decision.action, decision.slot) == (Action.LOCK, SAT)

    def test_only_one_compromise_per_plan(self) -> None:
        offered = Slot(SUN.start + timedelta(minutes=30), SUN.slot_id)
        members = [
            replace(m, availability={**m.availability, offered.slot_id: Availability(N)})
            for m in self.members()
        ]
        plan = plan_for(members, slots=(SAT, SUN, offered))
        assert evaluate_plan(plan, members, NOW).action is Action.LOCK

    def test_no_new_proposals_after_the_deadline(self) -> None:
        members = self.members()
        assert evaluate_plan(plan_for(members), members, DEADLINE).action is Action.LOCK

    def test_can_rescue_a_plan_below_quorum(self) -> None:
        members = self.members()
        decision = evaluate_plan(plan_for(members, quorum=3), members, NOW)
        assert decision.action is Action.PROPOSE_COMPROMISE


class TestEvaluateLocked:
    @staticmethod
    def locked(members: list[Member], **changes: Any) -> Plan:
        return plan_for(members, status=PlanStatus.LOCKED, locked_slot=SAT.slot_id, **changes)

    def test_keeps_plan_when_quorum_survives(self) -> None:
        gone = person("B", Y, Y, status=MemberStatus.DECLINED)
        members = [organiser(), person("A", Y, Y), gone]
        assert evaluate_plan(self.locked(members), members, NOW).action is Action.KEEP

    def test_reopens_below_quorum(self) -> None:
        members = [organiser(), person("A", N, Y)]
        assert evaluate_plan(self.locked(members), members, NOW).action is Action.REOPEN

    def test_reopens_when_must_attend_drops_out(self) -> None:
        members = [organiser(), person("A", Y, Y), person("Priya", N, Y)]
        plan = self.locked(members, must_attend=("Priya",))
        decision = evaluate_plan(plan, members, NOW)
        assert decision.action is Action.REOPEN
        assert "Priya" in decision.reason

    def test_does_not_reopen_once_the_event_started(self) -> None:
        members = [organiser(), person("A", N, N)]
        assert evaluate_plan(self.locked(members), members, SAT.start).action is Action.KEEP

    def test_reopened_plan_can_lock_the_next_slot(self) -> None:
        members = [organiser(), person("A", N, Y)]
        plan = plan_for(members, status=PlanStatus.REOPENED)
        assert evaluate_plan(plan, members, NOW).slot == SUN


class TestNudges:
    @staticmethod
    def nudge(
        member: Member,
        now: datetime = NOW,
        timings: Timings = STANDARD_TIMINGS,
        **changes: Any,
    ) -> Nudge | None:
        return next_nudge(plan_for([organiser(), member], **changes), member, now, timings)

    def test_first_nudge_moves_out_of_quiet_hours(self) -> None:
        # 10:00 + 12h = 22:00, which is quiet, so it waits until morning.
        morning = datetime(2026, 12, 19, 8, 0, tzinfo=IST)
        assert self.nudge(person("A")) == Nudge(NudgeKind.FIRST, morning)

    def test_silence_is_measured_from_the_last_message(self) -> None:
        spoke = datetime(2026, 12, 19, 1, 0, tzinfo=IST)
        due = datetime(2026, 12, 19, 13, 0, tzinfo=IST)
        nudge = self.nudge(person("A", last_inbound_at=spoke), now=spoke)
        assert nudge == Nudge(NudgeKind.FIRST, due)

    def test_second_nudge_is_the_final_one(self) -> None:
        nudge = self.nudge(person("A", nudge_count=1, last_nudge_at=NOW))
        assert nudge == Nudge(NudgeKind.FINAL, DEADLINE - timedelta(hours=4))

    def test_late_joiner_gets_only_the_final_nudge(self) -> None:
        joined = DEADLINE - timedelta(hours=2)
        waiting = person("A", last_inbound_at=joined)
        assert self.nudge(waiting, now=joined) == Nudge(NudgeKind.FINAL, joined)
        sent = replace(waiting, nudge_count=1, last_nudge_at=joined)
        assert self.nudge(sent, now=joined) is None

    def test_final_nudge_moves_to_the_evening_before_quiet_hours(self) -> None:
        deadline = datetime(2026, 12, 20, 9, 0, tzinfo=IST)
        nudge = self.nudge(person("A", nudge_count=1, last_nudge_at=NOW), deadline=deadline)
        assert nudge == Nudge(NudgeKind.FINAL, datetime(2026, 12, 19, 21, 30, tzinfo=IST))

    def test_no_nudge_if_only_quiet_hours_remain(self) -> None:
        deadline = datetime(2026, 12, 20, 7, 0, tzinfo=IST)
        night = datetime(2026, 12, 19, 23, 0, tzinfo=IST)
        assert self.nudge(person("A"), now=night, deadline=deadline) is None

    @pytest.mark.parametrize(
        "member",
        [
            person("A", Y, Y),
            person("A", status=MemberStatus.OPTED_OUT),
            person("A", status=MemberStatus.DECLINED),
            person("A", status=MemberStatus.INVITED),
            person("A", nudge_count=2),
        ],
        ids=["answered", "opted_out", "declined", "never_messaged_us", "two_already"],
    )
    def test_people_we_leave_alone(self, member: Member) -> None:
        assert self.nudge(member) is None

    def test_no_nudges_once_locked_or_past_deadline(self) -> None:
        locked = {"status": PlanStatus.LOCKED, "locked_slot": SAT.slot_id}
        assert self.nudge(person("A"), **locked) is None
        assert self.nudge(person("A"), now=DEADLINE) is None

    def test_demo_mode_nudges_within_minutes_even_at_night(self) -> None:
        night = datetime(2026, 12, 19, 23, 0, tzinfo=IST)
        member = person("A", last_inbound_at=night)
        nudge = self.nudge(member, night, DEMO_TIMINGS, deadline=night + timedelta(minutes=6))
        assert nudge == Nudge(NudgeKind.FIRST, night + timedelta(minutes=2))

    @pytest.mark.parametrize(
        ("hour", "quiet"), [(21, False), (22, True), (3, True), (7, True), (8, False)]
    )
    def test_quiet_hour_boundaries(self, hour: int, quiet: bool) -> None:
        moment = datetime(2026, 12, 19, hour, 0, tzinfo=IST)
        assert in_quiet_hours(moment, STANDARD_TIMINGS) is quiet
