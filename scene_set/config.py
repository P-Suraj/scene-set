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
