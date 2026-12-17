"""The short live scenario behind `simulate.py --live`: real model, in-memory database.

Eleven chat turns, so it costs a few cents. It checks that the model understood each message
by looking at what was saved, not at how the reply was worded.
"""

from __future__ import annotations

import textwrap
from collections import Counter
from datetime import datetime

from local_table import local_store

from scene_set.agent.chat import ChatAgent, ChatReply, bedrock_model
from scene_set.config import model_settings
from scene_set.conversation import Conversation
from scene_set.models import IST, Plan
from scene_set.store import PlanStore

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=IST)
# Indian mobile numbers never start with 0, so these can't belong to anyone.
PHONES = {
    "Aarav": "910000000000",
    "Priya": "910000000001",
    "Kabir": "910000000002",
    "Meera": "910000000003",
}
NAMES = {phone: name for name, phone in PHONES.items()}
WED, THU, FRI = "2026-12-30T19:00", "2026-12-31T19:00", "2027-01-01T19:00"
FRI_LATE = "2027-01-01T19:30"
# Anthropic list prices in dollars per million tokens. Check the Bedrock price page for yours.
PRICES = {
    "inputTokens": 2.0,
    "outputTokens": 10.0,
    "cacheReadInputTokens": 0.1,
    "cacheWriteInputTokens": 2.5,
}


class LiveRun:
    def __init__(self, store: PlanStore) -> None:
        self.store = store
        self.usage: Counter[str] = Counter()
        self.failures: list[str] = []
        self.conversation = Conversation(
            store,
            ChatAgent(bedrock_model(model_settings())),
            lambda: NOW,
            bot_number="15550001111",
            on_reply=self._track,
        )

    def _track(self, reply: ChatReply) -> None:
        self.usage.update(reply.usage)
        if reply.text is None:
            self.failures.append(f"model stopped with {reply.stop_reason}")

    def say(self, name: str, text: str) -> None:
        print(f"\n{name}: {text}")
        for message in self.conversation.handle(PHONES[name], name, text):
            body = textwrap.indent(message.text, "    | ")
            print(f"  -> {NAMES[message.phone]}\n{body}")

    @property
    def plan(self) -> Plan | None:
        plan_id = self.store.active_plan_id(PHONES["Aarav"])
        return self.store.get_plan(plan_id) if plan_id else None

    def check(self, what: str, expected: object, actual: object) -> None:
        passed = expected == actual
        print(f"  [{'PASS' if passed else 'FAIL'}] {what}")
        if not passed:
            self.failures.append(f"{what}: expected {expected}, got {actual}")

    def check_answers(self, name: str, expected: dict[str, str]) -> None:
        assert self.plan
        member = self.store.get_member(self.plan.plan_id, PHONES[name])
        assert member
        actual = {
            slot_id: given.answer.value
            + (f" from {given.not_before:%H:%M}" if given.not_before else "")
            for slot_id, given in member.availability.items()
        }
        self.check(f"{name}'s answers", expected, actual)

    def report(self) -> int:
        cost = sum(self.usage[key] * price for key, price in PRICES.items()) / 1_000_000
        print(f"\nTokens: {dict(self.usage)}")
        print(f"Estimated cost at Anthropic list prices: ${cost:.3f}")
        print("All checks passed." if not self.failures else "Failed:")
        for failure in self.failures:
            print(f"- {failure}")
        return 1 if self.failures else 0


def play(run: LiveRun) -> None:
    run.say(
        "Aarav",
        "New Year dinner with 3 friends, sometime Dec 30 - Jan 1, evening, around 800 each, "
        "near Banjara Hills",
    )
    run.check("asks for missing details before creating", None, run.plan)
    run.say("Aarav", "decide by 28th 8pm. Priya has to be there. min 3 people incl me")
    plan = run.plan
    if plan is None:
        run.failures.append("no plan was created, so the rest was skipped")
        return
    run.check("options", (WED, THU, FRI), tuple(slot.slot_id for slot in plan.slots))
    run.check("rules", (3, 3, ("Priya",)), (plan.quorum, plan.expected_guests, plan.must_attend))
    run.check("deadline", datetime(2026, 12, 28, 20, 0, tzinfo=IST), plan.deadline)

    for friend in ("Priya", "Kabir", "Meera"):
        run.say(friend, f"JOIN-{plan.join_code}")
    run.say("Priya", "30th I'm out, rest are fine. also I'm veg")
    run.check_answers("Priya", {WED: "no", THU: "yes", FRI: "yes"})
    run.say("Kabir", "yaar 30 ko office hai aur 31st family ke saath. 1st pakka")
    run.check_answers("Kabir", {WED: "no", THU: "no", FRI: "yes"})
    run.say("Aarav", "status?")
    run.say("Meera", "31 works, 1st only after 7:30 coz train, not 30th")
    run.check_answers("Meera", {WED: "no", THU: "yes", FRI: "yes from 19:30", FRI_LATE: "yes"})

    run.say("Aarav", "yes works")
    run.say("Priya", "haan chalega")
    run.say("Kabir", "done")
    run.check("locks the compromise", FRI_LATE, run.plan and run.plan.locked_slot)
    run.say("Priya", "ugh sorry, 1st is completely off for me now. 31st still ok")
    run.check("moves when a must-attend drops out", THU, run.plan and run.plan.locked_slot)


def main() -> int:
    settings = model_settings()
    print(f"Model {settings.model_id} in {settings.region}, effort {settings.effort}")
    with local_store(allow_bedrock=True) as store:
        run = LiveRun(store)
        play(run)
        return run.report()
