"""Runs one chat turn through a Strands agent on Amazon Bedrock."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from strands import Agent
from strands.hooks import AfterToolCallEvent
from strands.models import BedrockModel, Model
from strands.tools.executors import SequentialToolExecutor

from scene_set.agent.tools import Tool
from scene_set.config import ModelSettings
from scene_set.store import ChatTurn

# A normal turn takes two model calls: one to use tools, one to reply.
MAX_MODEL_CALLS = 6
# Nova writes its reasoning into the reply inside these tags. An unclosed one hides the rest.
REASONING = re.compile(r"<thinking>.*?(</thinking>|\Z)", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class ChatReply:
    text: str | None
    """None when the model produced nothing usable, for example after a refusal."""
    stop_reason: str
    usage: dict[str, int]


class Replier(Protocol):
    """What the conversation needs from a provider: one reply, using the given tools."""

    def reply(
        self,
        prompt: str,
        facts: str,
        history: Sequence[ChatTurn],
        text: str,
        tools: Sequence[Tool],
    ) -> ChatReply: ...


def make_agent(settings: ModelSettings) -> Replier:
    if settings.provider == "rules":
        from scene_set.agent.rules import RulesAgent

        return RulesAgent()
    if settings.provider != "bedrock":
        raise ValueError(f"Unknown MODEL_PROVIDER {settings.provider!r}: use bedrock or rules")
    return ChatAgent(bedrock_model(settings))


class ChatAgent:
    def __init__(self, model: Model) -> None:
        self._model = model

    def reply(
        self,
        prompt: str,
        facts: str,
        history: Sequence[ChatTurn],
        text: str,
        tools: Sequence[Tool],
    ) -> ChatReply:
        agent = Agent(
            model=self._model,
            # The cache point covers the tools and the fixed prompt, but not the live facts.
            system_prompt=[
                {"text": prompt},
                {"cachePoint": {"type": "default"}},
                {"text": f"Facts right now:\n{facts}"},
            ],
            messages=to_messages(history),
            tools=list(tools),
            tool_executor=SequentialToolExecutor(),
            callback_handler=None,
            hooks=[_raise_unexpected_errors],
        )
        result = agent(text, limits={"turns": MAX_MODEL_CALLS})
        answer = visible_text(str(result)) if result.stop_reason == "end_turn" else ""
        usage = {
            key: value
            for key, value in result.metrics.accumulated_usage.items()
            if isinstance(value, int)
        }
        return ChatReply(answer or None, str(result.stop_reason), usage)


def _raise_unexpected_errors(event: AfterToolCallEvent) -> None:
    """Let the model see bad input, but not outages: those must fail the turn so it is retried."""
    if event.exception and not isinstance(event.exception, ValueError | KeyError):
        raise event.exception


def bedrock_model(settings: ModelSettings) -> BedrockModel:
    return BedrockModel(
        model_id=settings.model_id,
        region_name=settings.region,
        max_tokens=settings.max_tokens,
        **_model_options(settings),
    )


def _model_options(settings: ModelSettings) -> dict[str, Any]:
    """Options that differ between model families. Each rejects or ignores the other's."""
    if "anthropic." in settings.model_id:
        return {
            "additional_request_fields": {
                "thinking": {"type": "adaptive"},
                "output_config": {"effort": settings.effort},
            }
        }
    if "amazon.nova" in settings.model_id:
        return {"temperature": 0.0}  # AWS recommends greedy decoding for Nova's tool calls
    return {}


def visible_text(text: str) -> str:
    return REASONING.sub("", text).strip()


def to_messages(history: Sequence[ChatTurn]) -> list[Any]:
    """Turn stored text into alternating messages, starting with the user.

    Only text is replayed. Tool results from earlier turns would be stale, and the current
    state is in the system prompt.
    """
    merged: list[ChatTurn] = []
    for turn in history:
        if merged and merged[-1].role == turn.role:
            merged[-1] = ChatTurn(turn.role, f"{merged[-1].text}\n\n{turn.text}")
        elif merged or turn.role == "user":
            merged.append(turn)
    if merged and merged[-1].role == "user":
        merged.pop()  # the new message follows, and two user messages in a row aren't allowed
    return [{"role": turn.role, "content": [{"text": turn.text}]} for turn in merged]
