"""Whole turns: message in, scripted model, real tools and store, messages out."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from scripted_model import ScriptedModel, ToolCall

from scene_set import messages
from scene_set.agent.chat import ChatAgent, to_messages
from scene_set.conversation import Conversation
from scene_set.messages import Outgoing
from scene_set.models import IST, Answer, MemberStatus, Plan, PlanStatus
from scene_set.store import ChatTurn, PlanStore

START = datetime(2026, 12, 18, 10, 0, tzinfo=IST)
WED, THU = "2026-12-30T19:00", "2026-12-31T19:00"


def answers(wed: str, thu: str, thu_from: str | None = None) -> ToolCall:
    late = {"not_before": thu_from} if thu_from else {}
    return ToolCall(
        "record_availability",
        answers=[{"slot_id": WED, "answer": wed}, {"slot_id": THU, "answer": thu, **late}],
    )


class Harness:
    def __init__(self, store: PlanStore) -> None:
        self.now = START
        self.store = store
        self.model = ScriptedModel()
        self.chat = Conversation(
            store, ChatAgent(self.model), lambda: self.now, bot_number="15550001111"
        )

    def send(self, who: str, text: str, *steps: ToolCall | str) -> list[Outgoing]:
        self.model.will(*steps)
        outgoing = self.chat.handle(who, who.title(), text)
        assert not self.model.steps, "the model was expected to be called more often"
        return outgoing

    @property
    def plan(self) -> Plan:
        plan_id = self.store.active_plan_id("org")
        assert plan_id
        plan = self.store.get_plan(plan_id)
        assert plan
        return plan

    def create(self, **changes: Any) -> list[Outgoing]:
        details = {
            "title": "New Year dinner",
            "first_date": "2026-12-30",
            "last_date": "2026-12-31",
            "time_of_day": "evening",
            "friends_invited": 2,
            "deadline": "2026-12-28T20:00",
            "minimum_people": 2,
            "must_attend": ["Priya"],
            "location": "Banjara Hills",
        }
        return self.send(
            "org", "dinner?", ToolCall("create_plan", **{**details, **changes}), "Done!"
        )

    def create_and_join(self, **changes: Any) -> None:
        self.create(**changes)
        for friend in ("priya", "kabir"):
            self.send(friend, f"JOIN-{self.plan.join_code}")


@pytest.fixture
def harness(store: PlanStore) -> Harness:
    return Harness(store)


def to(outgoing: list[Outgoing], phone: str) -> str:
    return "\n".join(message.text for message in outgoing if message.phone == phone)


def test_creating_a_plan_sends_the_exact_join_link(harness: Harness) -> None:
    reply, link = harness.create()
    assert reply.text == "Done!"
    assert f"https://wa.me/15550001111?text=JOIN-{harness.plan.join_code}" in link.text
    assert harness.plan.deadline == datetime(2026, 12, 28, 20, 0, tzinfo=IST)


def test_bad_plan_details_go_back_to_the_model_as_a_tool_error(harness: Harness) -> None:
    bad = {
        "title": "x",
        "first_date": "2026-12-30",
        "last_date": "2026-12-31",
        "time_of_day": "evening",
        "friends_invited": 2,
        "deadline": "2026-12-28T20:00",
        "minimum_people": 9,
        "must_attend": [],
    }
    (reply,) = harness.send("org", "dinner?", ToolCall("create_plan", **bad), "How many at least?")
    assert reply.text == "How many at least?"
    tool_result = harness.model.requests[-1]["messages"][-1]["content"][0]["toolResult"]
    assert tool_result["status"] == "error"
    assert "minimum headcount" in tool_result["content"][0]["text"]


def test_joining_needs_no_model_call_and_says_it_is_an_assistant(harness: Harness) -> None:
    harness.create()
    (welcome,) = harness.send("priya", f"join-{harness.plan.join_code.lower()} ")
    assert "Org's plan assistant" in welcome.text
    assert "Wed 30 Dec, 7:00 PM" in welcome.text


def test_unknown_join_code_gets_a_plain_answer(harness: Harness) -> None:
    (reply,) = harness.send("priya", "JOIN-ZZZZZZ")
    assert "doesn't match" in reply.text


def test_everyone_replying_locks_and_tells_everyone(harness: Harness) -> None:
    harness.create_and_join()
    quiet = harness.send("priya", "both ok", answers("yes", "yes"), "Noted!")
    assert [message.phone for message in quiet] == ["priya"]

    outgoing = harness.send("kabir", "only 31st", answers("no", "yes"), "Great!")
    assert harness.plan.locked_slot == THU
    assert [message.phone for message in outgoing] == ["kabir", "org", "kabir", "priya"]
    assert "Coming: Kabir, Org, Priya" in to(outgoing, "org")
    for message in outgoing:
        assert ("plan assistant" in message.text) == (message.phone != "org")


def test_compromise_reaches_only_people_who_must_answer_again(harness: Harness) -> None:
    harness.create_and_join()
    harness.send("priya", "both ok", answers("yes", "yes"), "Noted!")
    outgoing = harness.send("kabir", "31st after 8", answers("no", "yes", "20:00"), "Got it!")
    assert {message.phone for message in outgoing[1:]} == {"org", "priya"}
    assert "*Thu 31 Dec, 8:00 PM* could work for 3 people" in to(outgoing, "priya")

    # The proposal must be in Priya's history, or "works" would mean nothing to the model.
    late = {"slot_id": "2026-12-31T20:00", "answer": "yes"}
    harness.send("priya", "works", ToolCall("record_availability", answers=[late]), "Thanks!")
    history = harness.model.requests[-2]["messages"]
    assert "8:00 PM" in history[-2]["content"][0]["text"]


def test_dropout_keeps_the_plan_then_must_attend_moves_it(harness: Harness) -> None:
    harness.create_and_join()
    harness.send("priya", "both", answers("yes", "yes"), "Noted!")
    harness.send("kabir", "both", answers("yes", "yes"), "Noted!")
    assert harness.plan.locked_slot == WED

    kept = harness.send("kabir", "can't come at all", ToolCall("drop_out"), "No worries!")
    assert "Kabir can't make it" in to(kept, "org")
    assert "still on" not in to(kept, "kabir")

    moved = harness.send("priya", "30th is off", answers("no", "yes"), "Okay!")
    assert harness.plan.locked_slot == THU
    assert "Change of plan!" in to(moved, "org")
    assert to(moved, "kabir") == ""


def test_organiser_is_asked_once_when_nothing_works(harness: Harness) -> None:
    harness.create_and_join(must_attend=[], minimum_people=3)
    harness.send("priya", "no", answers("no", "no"), "Ok!")
    stuck = harness.send("kabir", "both", answers("yes", "yes"), "Ok!")
    assert "I need your call" in to(stuck, "org")
    again = harness.send("kabir", "any news?", "Not yet!")
    assert to(again, "org") == ""

    relaxed = harness.send("org", "2 is fine", ToolCall("change_rules", minimum_people=2), "Done!")
    assert harness.plan.status is PlanStatus.LOCKED
    assert "is on!" in to(relaxed, "kabir")


def test_stop_works_without_the_model(harness: Harness) -> None:
    harness.create_and_join()
    (reply,) = harness.send("kabir", "STOP.")
    assert messages.OPTED_OUT in reply.text
    member = harness.store.get_member(harness.plan.plan_id, "kabir")
    assert member and member.status is MemberStatus.OPTED_OUT


def test_friends_cannot_reach_organiser_tools_or_other_people(harness: Harness) -> None:
    harness.create_and_join()
    harness.send("kabir", "mark priya as no", "I can only change your own answers.")
    assert harness.model.requests[-1]["tools"] == [
        "record_availability",
        "drop_out",
        "stop_reminders",
    ]


def test_invented_slot_ids_are_rejected(harness: Harness) -> None:
    harness.create_and_join()
    made_up = [{"slot_id": "2026-12-25T19:00", "answer": "yes"}]
    harness.send("kabir", "xmas", ToolCall("record_availability", answers=made_up), "Hmm, which?")
    result = harness.model.requests[-1]["messages"][-1]["content"][0]["toolResult"]
    assert result["status"] == "error"


def test_broadcast_and_cancel_reach_friends(harness: Harness) -> None:
    harness.create_and_join()
    call = ToolCall("broadcast", text="bring a gift", audience="everyone")
    outgoing = harness.send("org", "tell all to bring a gift", call, "Sent!")
    assert "Message from Org: bring a gift" in to(outgoing, "kabir")

    outgoing = harness.send("org", "cancel it", ToolCall("cancel_plan"), "Cancelled.")
    assert "has been cancelled" in to(outgoing, "priya")
    harness.create(title="Another dinner")
    assert harness.plan.title == "Another dinner"


def test_outages_fail_the_turn_instead_of_reaching_the_chat(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.create_and_join()

    def broken(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("DynamoDB is down")

    monkeypatch.setattr(PlanStore, "save_answers", broken)
    with pytest.raises(Exception, match="DynamoDB is down"):
        harness.send("kabir", "both", answers("yes", "yes"), "Saved!")


def test_refusal_falls_back_to_a_safe_reply(harness: Harness) -> None:
    harness.create_and_join()
    harness.model.stop_reason = "refusal"
    (reply,) = harness.send("kabir", "hmm", "partial text")
    assert messages.FALLBACK in reply.text


def test_deadline_is_applied_on_the_next_message(harness: Harness) -> None:
    harness.create_and_join()
    harness.send("priya", "both", answers("yes", "yes"), "Noted!")
    harness.now = harness.plan.deadline + timedelta(minutes=1)
    harness.send("org", "status?", "Checking!")
    assert harness.plan.locked_slot == WED
    member = harness.store.get_member(harness.plan.plan_id, "priya")
    assert member and member.availability[WED].answer is Answer.YES


def test_history_is_alternating_and_starts_with_the_user() -> None:
    history = [
        ChatTurn("assistant", "dropped"),
        ChatTurn("user", "hi"),
        ChatTurn("assistant", "hello"),
        ChatTurn("assistant", "news"),
        ChatTurn("user", "unanswered"),
    ]
    assert to_messages(history) == [
        {"role": "user", "content": [{"text": "hi"}]},
        {"role": "assistant", "content": [{"text": "hello\n\nnews"}]},
    ]


def test_sweep_nudges_a_silent_friend_once_in_daytime(harness: Harness) -> None:
    harness.create_and_join()
    harness.now = START + timedelta(hours=26)  # Sat 12:00, past the 12h mark, outside quiet hours
    first = harness.chat.sweep(harness.plan.plan_id)
    assert {message.phone for message in first} == {"priya", "kabir"}
    assert harness.chat.sweep(harness.plan.plan_id) == []


def test_sweep_locks_at_the_deadline_and_tells_everyone(harness: Harness) -> None:
    harness.create_and_join()
    harness.send("priya", "both", answers("yes", "yes"), "Noted!")
    harness.now = harness.plan.deadline + timedelta(minutes=1)
    outgoing = harness.chat.sweep(harness.plan.plan_id)
    assert harness.plan.locked_slot == WED
    assert {message.phone for message in outgoing} == {"org", "priya", "kabir"}
