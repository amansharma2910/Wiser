"""The calendar adapter interface.

ADR 0015: free and busy times only, from Google Calendar, hand-rolled on
httpx. No Google type crosses this boundary (slot-picker M11), so the slot
picker reads busy blocks and nothing else, and an import-linter contract keeps
the vendor module out of the processing core.

The refresh token is passed per call rather than held by the adapter. It
lives encrypted in Postgres (ADR 0015 decision 4) and is decrypted by the
slot picker for the one call that needs it, so no long-lived object carries
the plaintext.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

# ADR 0015 decision 2. The narrowest scope that authorises freebusy.query.
FREEBUSY_SCOPE = "https://www.googleapis.com/auth/calendar.freebusy"


@dataclass(frozen=True)
class BusyBlock:
    """One busy interval, timezone aware. Never a title, attendee or note."""

    start: datetime
    end: datetime


class CalendarError(Exception):
    """Any calendar failure. The slot picker falls back to the fixed slot."""


class CalendarTimeoutError(CalendarError):
    """No answer inside ADR 0006 parameter 31's bound."""


class CalendarAuthError(CalendarError):
    """The refresh token is revoked, expired or otherwise refused. Retrying
    cannot help; the learner is asked once to reconnect (slot-picker M10)."""


@runtime_checkable
class CalendarAdapter(Protocol):
    name: str

    async def busy(self, *, refresh_token: str, start: datetime, end: datetime) -> list[BusyBlock]:
        """Busy blocks on the primary calendar between two instants.

        Raises CalendarTimeoutError, CalendarAuthError or CalendarError.
        """
        ...

    async def revoke(self, *, refresh_token: str) -> None:
        """Revoke the token at Google. Raises CalendarError on failure."""
        ...

    async def close(self) -> None: ...
