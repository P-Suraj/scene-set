"""Run a whole plan locally with scripted friends: no AWS account, WhatsApp or model needed.

    uv run python scripts/simulate.py          # scripted, free
    uv run python scripts/simulate.py --live   # short run with the real model on Bedrock
    uv run python scripts/simulate.py --rules  # the same chat scenario, rules provider, free

In the scripted run, the "heard as" lines stand in for the LLM: they are what it should
extract from each message. Everything after that (scoring, nudges, compromise, lock, reopen) is
the real code running against an in-memory DynamoDB.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, time

from local_table import local_store

from scene_set import logic
from scene_set.config import STANDARD_TIMINGS
from scene_set.logic import Action, NudgeKind
from scene_set.models import IST, Answer, Availability, Plan
from scene_set.service import PlanRequest, PlanService
from scene_set.store import PlanStore

YES, MAYBE, NO = (Availability(answer) for answer in (Answer.YES, Answer.MAYBE, Answer.NO))
# Indian mobile numbers never start with 0, so these can't belong to anyone.
ORGANISER = ("910000000000", "Aarav")
FRIENDS = {
    "Priya": "910000000001",
    "Kabir": "910000000002",
    "Meera": "910000000003",
    "Rohan": "910000000004",
    "Zoya": "910000000005",
}
MON, TUE, WED, THU, FRI = (
    "2026-12-28T19:00",
    "2026-12-29T19:00",
    "2026-12-30T19:00",
    "2026-12-31T19:00",
    "2027-01-01T19:00",
)
FRI_LATE = "2027-01-01T19:30"
INDENT = " " * 25


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


class Simulation:
    def __init__(self, store: PlanStore) -> None:
        self.now = at(18, 10)
        self.store = store
        self.service = PlanService(store, lambda: self.now)
        self.plan: Plan = self.service.create_plan(
            *ORGANISER,
            PlanRequest(
                title="New Year dinner",
                window_start=date(2026, 12, 28),
                window_end=date(2027, 1, 1),
                time_pref="evening",
                deadline=at(20, 20),
                quorum=4,
                expected_guests=len(FRIENDS),
                must_attend=("Priya",),
                location="Banjara Hills",
                budget="Rs 800 each",
            ),
        )
        self.say("AGENT", f"{self.plan.title} created, join code {self.plan.join_code}")

    def say(self, who: str, text: str) -> None:
        print(f"{self.now:%a %d %b %H:%M}  {who:<6} {text}")

    def wait_until(self, moment: datetime) -> None:
        """Move the clock forward, sending every nudge that falls due on the way."""
        while True:
            plan = self.store.get_plan(self.plan.plan_id)
            assert plan is not None
            due = [
                (nudge.at, nudge.kind, member)
                for member in self.store.list_members(plan.plan_id)
                if (nudge := logic.next_nudge(plan, member, self.now, STANDARD_TIMINGS))
                and nudge.at <= moment
            ]
            if not due:
                break
            self.now, kind, member = min(due, key=lambda entry: entry[0])
            text = "still need your dates" if kind is NudgeKind.FIRST else "locking it in tonight"
            self.say("NUDGE", f"-> {member.name}: {text} ({kind.value})")
            self.store.record_nudge(plan.plan_id, member.phone, self.now)
        self.now = moment

    def join(self, name: str) -> None:
        self.service.join(self.plan.join_code, FRIENDS[name], name)
        self.say(name, "[taps the join link]")

    def reply(self, name: str, text: str, answers: dict[str, Availability]) -> None:
        phone = FRIENDS.get(name, ORGANISER[0])
        self.store.record_inbound(self.plan.plan_id, phone, self.now)
        self.service.record_availability(self.plan.plan_id, phone, answers, text)
        self.say(name, f'"{text}"')
        heard = ", ".join(
            f"{slot[5:10]} {given.answer}"
            + (f" from {given.not_before:%H:%M}" if given.not_before else "")
            for slot, given in answers.items()
        )
        print(f"{INDENT}heard as: {heard}")
        self.decide()

    def decide(self) -> None:
        decision = self.service.advance(self.plan.plan_id)
        self.say("AGENT", f"{decision.action.value.upper()}: {decision.reason}")
        if decision.action is Action.REOPEN:
            self.decide()

    def show_status(self) -> None:
        status = self.service.status(self.plan.plan_id)
        self.say("STATUS", f"{status.plan.status.value}, locked slot: {status.plan.locked_slot}")
        print(f"{INDENT}replied: {', '.join(status.replied) or 'nobody'}")
        print(f"{INDENT}pending: {', '.join(status.pending) or 'nobody'}")
        for score in status.scores:
            flag = "" if score.valid else "  (must-attend can't make it)"
            print(f"{INDENT}{score.slot.label:<22} {score.score:.1f} points{flag}")


def run(store: PlanStore) -> Simulation:
    sim = Simulation(store)
    for name in FRIENDS:
        sim.join(name)

    sim.wait_until(at(18, 10, 20))
    sim.reply(
        "Priya",
        "29 and 30 are out, rest I'm free!!",
        {MON: YES, TUE: NO, WED: NO, THU: YES, FRI: YES},
    )
    sim.reply(
        "Kabir",
        "yaar 31st family ke saath hai, 1st pakka. baaki days office",
        {MON: NO, TUE: NO, WED: NO, THU: NO, FRI: YES},
    )
    sim.wait_until(at(18, 18))
    sim.reply(
        "Meera",
        "31 works, 1st only after 7:30 coz train. 28 maybe, not the others",
        {MON: MAYBE, TUE: NO, WED: NO, THU: YES, FRI: Availability(Answer.YES, time(19, 30))},
    )
    sim.reply(
        "Rohan",
        "I'm in for anything 30th onwards",
        {MON: NO, TUE: NO, WED: YES, THU: YES, FRI: YES},
    )
    sim.show_status()

    # Zoya goes quiet and gets the first nudge the next morning.
    sim.wait_until(at(19, 11))
    sim.reply(
        "Zoya",
        "omg sorry!! only 31 or 1, both fine",
        {MON: NO, TUE: NO, WED: NO, THU: YES, FRI: YES},
    )
    for name in ("Aarav", "Priya", "Kabir", "Rohan", "Zoya"):
        sim.reply(name, "7:30 on the 1st works", {FRI_LATE: YES})

    sim.wait_until(at(22, 12))
    print("\n--- Rohan drops out; the plan survives ---")
    sim.say("Rohan", '"guys I have to travel, can\'t make it at all"')
    sim.service.drop_out(sim.plan.plan_id, FRIENDS["Rohan"])
    sim.decide()

    print("\n--- Priya, who must attend, loses the 1st; the plan moves ---")
    sim.reply("Priya", "1st is gone for me, 31st still ok", {FRI: NO, FRI_LATE: NO})
    sim.show_status()
    return sim


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a whole plan locally.")
    parser.add_argument("--live", action="store_true", help="use the real model (costs money)")
    parser.add_argument(
        "--rules", action="store_true", help="the live chat scenario with the rules provider (free)"
    )
    args = parser.parse_args()
    if args.live or args.rules:
        import live_run

        return live_run.main("rules" if args.rules else None)
    with local_store() as store:
        run(store)
    return 0


if __name__ == "__main__":
    sys.exit(main())
