"""The calendar adapter interface.

Free and busy times only (ADR 0015 decisions 5 to 7, which stand). Since ADR
0023 the connection is held by Composio: Wiser stores a connection reference
and no Google token, and passes that reference per call. No vendor type
crosses this boundary (slot-picker M11), so the slot picker reads busy blocks
and nothing else, and an import-linter contract keeps the vendor module out
of the processing core.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable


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
    """The connection is revoked, expired or otherwise refused. Retrying
    cannot help; the learner is asked once to reconnect (slot-picker M10)."""


@dataclass(frozen=True)
class CalendarConnection:
    """ADR 0023 decision 1. A reference to a connection Composio holds."""

    account_id: str
    user_id: str


@runtime_checkable
class CalendarAdapter(Protocol):
    name: str

    async def busy(
        self, *, connection: CalendarConnection, start: datetime, end: datetime
    ) -> list[BusyBlock]:
        """Busy blocks on the primary calendar between two instants.

        Raises CalendarTimeoutError, CalendarAuthError or CalendarError.
        """
        ...

    async def revoke(self, *, connection: CalendarConnection) -> None:
        """Revoke and delete the connection. Raises CalendarError on failure."""
        ...

    async def close(self) -> None: ...
