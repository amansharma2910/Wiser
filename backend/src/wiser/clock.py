"""Injectable time.

Every timestamp the application writes, and every time comparison it sends to
Postgres, comes from a Clock rather than from ``now()`` in SQL or
``datetime.now()`` in Python. Two reasons:

1. The scheduler, lease and quiet hours tests need to advance time without
   sleeping, per QA section 12.3 (compressed clock).
2. Mixing a database default with an application clock produces tests that
   disagree with wall clock in ways that are very hard to read.

Rule, binding: application code always supplies the timestamp. Database
defaults exist only as a backstop for rows written outside the application.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    """A source of the current instant, always timezone aware and in UTC."""

    def now(self) -> datetime: ...


class SystemClock:
    """Wall clock time. The only clock used outside tests."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class ManualClock:
    """A clock the caller advances by hand. Test use only."""

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            raise ValueError("ManualClock requires a timezone aware start")
        self._now = start.astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float = 0, **kwargs: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds, **kwargs)
        return self._now

    def set(self, moment: datetime) -> datetime:
        self._now = moment.astimezone(UTC)
        return self._now


class OffsetClock:
    """Wall clock time shifted by a fixed number of hours. Dev only.

    Session-engine QA: manual testers jump days to exercise reviews, holds,
    slides and pauses. Every timestamp already comes from the injected clock,
    so this is a wrapper, not a refactor. Configuration refuses it in
    production, and startup logs a CRITICAL line when it is set (SE-AC-22).
    """

    def __init__(self, inner: Clock, *, hours: float) -> None:
        self._inner = inner
        self._offset = timedelta(hours=hours)

    def now(self) -> datetime:
        return self._inner.now() + self._offset
