"""Retry backoff (ADR 0006 parameter 5).

The schedule is 10s, 30s, 90s, 270s, 300s with full jitter, spanning roughly
twelve minutes in total. That total is only reached if every delay is used,
which is what settles the reading of AC-19's "retried exactly 5 times": one
initial attempt followed by five retries, so six sends at most and five waits.

Full jitter means the actual delay is drawn uniformly from zero to the base
value, which is what keeps retries from falling into lockstep with the
60 second scheduler tick.
"""

from __future__ import annotations

import random


def backoff_delay(attempt: int, schedule: list[int], *, jitter: bool = True) -> float:
    """Seconds to wait after ``attempt`` has failed. ``attempt`` is 1 based."""
    if attempt < 1:
        raise ValueError("attempt is 1 based")
    base = schedule[min(attempt, len(schedule)) - 1]
    if not jitter:
        return float(base)
    return random.uniform(0, float(base))  # noqa: S311  jitter, not cryptography
