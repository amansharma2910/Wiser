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

# Google's name for the account's own calendar, and the default set of
# calendars counted as busy (slot-picker C2).
PRIMARY = "primary"


@dataclass(frozen=True)
class CalendarInfo:
    """Slot-picker C2. One calendar the learner can choose to count as busy.
    The name is shown on the dashboard and never stored or logged; only the
    id of a chosen calendar is stored."""

    id: str
    name: str
    primary: bool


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
        self,
        *,
        connection: CalendarConnection,
        start: datetime,
        end: datetime,
        calendars: tuple[str, ...] = (PRIMARY,),
    ) -> list[BusyBlock]:
        """Busy blocks across the given calendars between two instants.

        Raises CalendarTimeoutError, CalendarAuthError or CalendarError.
        """
        ...

    async def calendars(self, *, connection: CalendarConnection) -> list[CalendarInfo]:
        """Slot-picker C2. The calendars the connection can read free and
        busy time from. Raises like ``busy``."""
        ...

    async def revoke(self, *, connection: CalendarConnection) -> None:
        """Revoke and delete the connection. Raises CalendarError on failure."""
        ...

    async def close(self) -> None: ...
