"""Differences between model families that would otherwise only show up in a paid call."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from scene_set.agent.chat import bedrock_model, visible_text
from scene_set.agent.tools import Turn, friend_tools, organiser_tools
from scene_set.config import model_settings
from scene_set.models import Plan
from scene_set.service import PlanService
from scene_set.store import PlanStore

NOW = datetime(2026, 12, 18, tzinfo=UTC)
PLAN = Plan("p", "Dinner", "org", (), NOW, 2, 1, "ABC234", NOW)


def request_for(model_id: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("MODEL_ID", model_id)
    model = bedrock_model(model_settings())
    return dict(model.format_request([{"role": "user", "content": [{"text": "hi"}]}]))


def test_nova_gets_greedy_decoding_and_no_claude_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    request = request_for("apac.amazon.nova-pro-v1:0", monkeypatch)
    assert request["inferenceConfig"]["temperature"] == 0
    assert "thinking" not in json.dumps(request)


def test_claude_gets_effort_and_no_temperature(monkeypatch: pytest.MonkeyPatch) -> None:
    request = request_for("global.anthropic.claude-sonnet-5-5", monkeypatch)
    assert request["additionalModelRequestFields"]["output_config"] == {"effort": "low"}
    assert "temperature" not in request["inferenceConfig"]


def test_tool_schemas_stay_within_what_nova_supports(store: PlanStore) -> None:
    turn = Turn(PlanService(store, lambda: NOW), store, lambda: NOW, "x", "X")
    tools = [*friend_tools(turn, PLAN), *organiser_tools(turn, PLAN), *organiser_tools(turn, None)]
    for tool in tools:
        schema = tool.tool_spec["inputSchema"]["json"]  # type: ignore[attr-defined]
        assert set(schema) <= {"type", "properties", "required"}, tool
        assert "$ref" not in json.dumps(schema)
        assert "anyOf" not in json.dumps(schema)


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("<thinking>They said yes.</thinking>\n\nSee you there!", "See you there!"),
        ("Sure <thinking>a\nb</thinking>thing", "Sure thing"),
        ("<thinking>cut off before", ""),
        ("No tags here", "No tags here"),
    ],
)
def test_reasoning_never_reaches_the_chat(raw: str, shown: str) -> None:
    assert visible_text(raw) == shown
