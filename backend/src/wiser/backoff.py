"""Retry backoff (ADR 0006 parameters 5 and 14).

The schedule is 10s, 30s, 90s, 270s, 300s with full jitter, spanning roughly
twelve minutes in total. That total is only reached if every delay is used,
which is what settles the reading of AC-19's "retried exactly 5 times": one
initial attempt followed by five retries, so six sends at most and five waits.

Full jitter means the actual delay is drawn uniformly from zero to the base
value, which is what keeps retries from falling into lockstep with the
60 second scheduler tick.

Moved out of the sender in Phase 2. Parameter 14 gives the worker's event
retry path the same schedule, and the model gateway uses the same shape with
a shorter schedule of its own, so this is a shared layer rather than one
module's helper. Reusing it keeps the system to one retry shape, which was
the stated reason for choosing the existing schedule over a new one.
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
