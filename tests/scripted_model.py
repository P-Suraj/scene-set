"""A stand-in for Bedrock that plays back scripted steps through the real Strands loop."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterable
from typing import Any

from strands.models import Model


class ToolCall:
    def __init__(self, name: str, **arguments: Any) -> None:
        self.name = name
        self.arguments = arguments


class ScriptedModel(Model):
    """Each model call consumes one step: a ToolCall, or a string as the final reply."""

    def __init__(self) -> None:
        self.steps: list[ToolCall | str] = []
        self.requests: list[dict[str, Any]] = []
        self.stop_reason = "end_turn"

    def will(self, *steps: ToolCall | str) -> None:
        assert not self.steps, f"Unused steps: {self.steps}"
        self.steps = list(steps)

    def update_config(self, **model_config: Any) -> None: ...

    def get_config(self) -> dict[str, Any]:
        return {}

    def structured_output(self, *args: Any, **kwargs: Any) -> AsyncGenerator[dict[str, Any], None]:
        raise NotImplementedError

    async def stream(  # type: ignore[override]
        self, messages: Any, tool_specs: Any = None, system_prompt: Any = None, **kwargs: Any
    ) -> AsyncIterable[Any]:
        self.requests.append(
            {
                "messages": json.loads(json.dumps(messages)),
                "tools": [spec["name"] for spec in tool_specs or []],
                "system": kwargs.get("system_prompt_content"),
            }
        )
        step = self.steps.pop(0)
        yield {"messageStart": {"role": "assistant"}}
        if isinstance(step, ToolCall):
            tool_use = {"name": step.name, "toolUseId": f"call-{len(self.requests)}"}
            yield {"contentBlockStart": {"start": {"toolUse": tool_use}}}
            yield {
                "contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(step.arguments)}}}
            }
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": step}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": self.stop_reason}}
