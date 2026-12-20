"""The rules provider: parsing on its own, and the whole live chat scenario without a model."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from live_run import LiveRun, play

from scene_set.agent.prompts import FRIEND_PROMPT
from scene_set.agent.rules import Option, RulesAgent, find_dates, read_answers, read_plan
from scene_set.models import IST
from scene_set.store import PlanStore

TODAY = date(2026, 12, 18)
NOW = datetime(2026, 12, 18, 10, 0, tzinfo=IST)


def option(slot_id: str, answered: bool = False) -> Option:
    start = datetime.fromisoformat(slot_id).replace(tzinfo=IST)
    return Option(slot_id, slot_id, start, answered)


WED, THU, FRI = option("2026-12-30T19:00"), option("2026-12-31T19:00"), option("2027-01-01T19:00")


def summary(text: str, options: list[Option] | None = None) -> dict[str, str]:
    found = read_answers(text, options or [WED, THU, FRI], TODAY)
    return {
        key[8:10]: value.answer + (f">{value.not_before}" if value.not_before else "")
        for key, value in found.items()
    }


def test_the_live_scenario_passes_without_a_model(store: PlanStore) -> None:
    run = LiveRun(store, RulesAgent())
    play(run)
    assert not run.failures


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("30th works, 31st only after 8", {"30": "yes", "31": "yes>20:00"}),
        ("can't do 31, maybe 1st", {"31": "no", "01": "maybe"}),
        ("30 and 31 work", {"30": "yes", "31": "yes"}),
        ("both are fine", {"30": "yes", "31": "yes", "01": "yes"}),
        ("wed no, thu yes, fri 8 ke baad", {"30": "no", "31": "yes", "01": "yes>20:00"}),
        ("1st only after 7:30 coz train", {"01": "yes>19:30"}),
        ("first one works, second not sure", {"30": "yes", "31": "maybe"}),
        ("haan chalega", {"30": "yes", "31": "yes", "01": "yes"}),
    ],
)
def test_reads_answers(text: str, expected: dict[str, str]) -> None:
    assert summary(text) == expected


def test_a_bare_yes_only_covers_unanswered_options() -> None:
    answered = [option("2026-12-30T19:00", answered=True), THU]
    assert summary("yes", answered) == {"31": "yes"}


def test_finds_dates_across_the_new_year() -> None:
    assert find_dates("Dec 30 - Jan 1", TODAY) == [date(2026, 12, 30), date(2027, 1, 1)]
    assert find_dates("30 or 31 dec", TODAY) == [date(2026, 12, 30), date(2026, 12, 31)]
    assert find_dates("3 friends, 800 each", TODAY) == []


def test_reads_a_whole_plan_from_one_message() -> None:
    details, missing = read_plan(
        [
            "Hi! Plan a New Year dinner with 2 friends, 30 or 31 Dec in the evening, at least 3 "
            "of us, decide by 29 Dec 6 PM. Priya must come. Near Banjara Hills."
        ],
        NOW,
    )
    assert missing == []
    assert details["title"] == "New Year dinner"
    assert (details["first_date"], details["last_date"]) == ("2026-12-30", "2026-12-31")
    assert (details["friends_invited"], details["minimum_people"]) == (2, 3)
    assert details["deadline"] == "2026-12-29T18:00"
    assert details["must_attend"] == ["Priya"]
    assert details["location"] == "Banjara Hills"


def test_asks_for_what_is_missing() -> None:
    _, missing = read_plan(["dinner with 4 friends on 30th"], NOW)
    assert len(missing) == 2  # deadline and minimum


def test_count_me_out_drops_out_and_stop_ends_reminders() -> None:
    called: list[str] = []
    tools = {
        name: (lambda name=name: called.append(name)) for name in ("drop_out", "stop_reminders")
    }
    facts = (
        "Now: Friday 18 December 2026, 10:00 IST\n"
        "- 2026-12-30T19:00 = Wed 30 Dec, 7:00 PM: NOT ANSWERED YET"
    )
    agent = RulesAgent()
    for text in ("sorry, count me out this time", "stop reminders please"):
        reply = agent.reply(FRIEND_PROMPT, facts, [], text, list(_named(tools).values()))
        assert reply.text
    assert called == ["drop_out", "stop_reminders"]


def _named(tools: dict[str, object]) -> dict[str, object]:
    """Give plain functions the `tool_name` the agent looks tools up by."""
    for name, function in tools.items():
        function.tool_name = name  # type: ignore[attr-defined]
    return tools
