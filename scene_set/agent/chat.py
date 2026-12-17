"""Runs one chat turn through a Strands agent on Amazon Bedrock."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from strands import Agent
from strands.hooks import AfterToolCallEvent
from strands.models import BedrockModel, Model
from strands.tools.executors import SequentialToolExecutor

from scene_set.agent.tools import Tool
from scene_set.config import ModelSettings
from scene_set.store import ChatTurn

# A normal turn takes two model calls: one to use tools, one to reply.
MAX_MODEL_CALLS = 6


@dataclass(frozen=True)
class ChatReply:
    text: str | None
    """None when the model produced nothing usable, for example after a refusal."""
    stop_reason: str
    usage: dict[str, int]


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
        answer = str(result).strip() if result.stop_reason == "end_turn" else ""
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
        additional_request_fields={
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": settings.effort},
        },
    )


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
