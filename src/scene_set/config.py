"""Runtime configuration. Nothing in here is secret."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import time, timedelta


@dataclass(frozen=True)
class Timings:
    """When the agent may nudge people."""

    first_nudge_after: timedelta
    final_nudge_before_deadline: timedelta
    quiet_start: time | None
    """None disables quiet hours."""
    quiet_end: time


STANDARD_TIMINGS = Timings(
    first_nudge_after=timedelta(hours=12),
    final_nudge_before_deadline=timedelta(hours=4),
    quiet_start=time(22, 0),
    quiet_end=time(8, 0),
)

# Quiet hours are off so a demo can be recorded at any time of day.
DEMO_TIMINGS = Timings(
    first_nudge_after=timedelta(minutes=2),
    final_nudge_before_deadline=timedelta(minutes=2),
    quiet_start=None,
    quiet_end=time(8, 0),
)


def demo_mode() -> bool:
    return os.environ.get("DEMO_MODE", "false").strip().lower() == "true"


def timings() -> Timings:
    return DEMO_TIMINGS if demo_mode() else STANDARD_TIMINGS


# Mumbai serves Nova only through the Asia Pacific cross-region profiles.
DEFAULT_MODEL_ID = "apac.amazon.nova-pro-v1:0"


@dataclass(frozen=True)
class ModelSettings:
    provider: str
    """bedrock (an LLM through Strands) or rules (deterministic parsing, no model)."""
    model_id: str
    region: str
    effort: str
    max_tokens: int


def model_settings() -> ModelSettings:
    return ModelSettings(
        provider=os.environ.get("MODEL_PROVIDER", "bedrock").strip().lower(),
        model_id=os.environ.get("MODEL_ID", DEFAULT_MODEL_ID),
        region=os.environ.get("BEDROCK_REGION", "ap-south-1"),
        # Claude only. Short chat turns don't need deep thinking, and low is quick and cheap.
        effort=os.environ.get("BEDROCK_EFFORT", "low"),
        max_tokens=int(os.environ.get("BEDROCK_MAX_TOKENS", "4000")),
    )
