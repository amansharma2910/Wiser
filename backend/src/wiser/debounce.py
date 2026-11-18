"""The batching decision (M5, AC-6).

A burst of messages should produce one run with full context, not one run per
message. The rule: wait until the newest pending event is at least the
debounce window old, then claim everything.

Reclaimable work skips the wait. It is already old by definition, and
recovering a crashed run's batch promptly is the point of having a lease.

Pure arithmetic, so the boundary behaviour is cheap to test.
"""

from __future__ import annotations

from datetime import datetime


def ready_to_claim(
    *,
    now: datetime,
    newest_pending: datetime | None,
    reclaimable: int,
    debounce_seconds: float,
) -> bool:
    if reclaimable > 0:
        return True
    if newest_pending is None:
        return False
    return (now - newest_pending).total_seconds() >= debounce_seconds
