"""A scripted calendar for tests (slot-picker M11).

Busy days, free gaps, failures, timeouts and revoked connections are all
scripted, so the slot picker's fallbacks are exercised without a network call.
The connect flow (ADR 0023) is scripted too: ``link`` hands out an account id
and ``status`` reports whatever a test sets.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from wiser.calendar.base import (
    PRIMARY,
    BusyBlock,
    CalendarAuthError,
    CalendarConnection,
    CalendarError,
    CalendarInfo,
)


class FakeCalendarAdapter:
    name = "fake"

    def __init__(self, *, auto_active: bool = False) -> None:
        # Dashboard M17: in local development a link is active at once.
        self.auto_active = auto_active
        self.blocks: list[BusyBlock] = []
        # Slot-picker C2. Blocks on calendars other than the primary one, and
        # the calendars the connection lists.
        self.calendar_blocks: dict[str, list[BusyBlock]] = {}
        self.listed: list[CalendarInfo] = [CalendarInfo(PRIMARY, "Primary", True)]
        self.fail_with: type[Exception] | None = None
        self.fail_forever: bool = False
        self.fail_next: int = 0
        self.calls: list[dict[str, Any]] = []
        self.revoked: list[str] = []
        self.revoke_fails = False
        self.statuses: dict[str, str] = {}
        self.links = 0
        self.closed = False

    def busy_between(self, start: datetime, end: datetime) -> None:
        self.blocks.append(BusyBlock(start=start, end=end))

    def clear(self) -> None:
        self.blocks.clear()

    async def busy(
        self,
        *,
        connection: CalendarConnection,
        start: datetime,
        end: datetime,
        calendars: tuple[str, ...] = (PRIMARY,),
    ) -> list[BusyBlock]:
        self.calls.append({"op": "busy", "start": start, "end": end, "calendars": calendars})
        if self.fail_forever or self.fail_next > 0:
            if not self.fail_forever:
                self.fail_next -= 1
            raise (self.fail_with or CalendarError)("simulated calendar failure")
        if connection.account_id in self.revoked:
            raise CalendarAuthError("connection revoked")
        blocks = list(self.blocks) if PRIMARY in calendars else []
        for calendar_id in calendars:
            blocks += self.calendar_blocks.get(calendar_id, [])
        return [block for block in blocks if block.end > start and block.start < end]

    async def calendars(self, *, connection: CalendarConnection) -> list[CalendarInfo]:
        self.calls.append({"op": "calendars"})
        if self.fail_forever:
            raise (self.fail_with or CalendarError)("simulated calendar failure")
        if connection.account_id in self.revoked:
            raise CalendarAuthError("connection revoked")
        return list(self.listed)

    async def revoke(self, *, connection: CalendarConnection) -> None:
        self.calls.append({"op": "revoke", "account_id": connection.account_id})
        if self.revoke_fails:
            raise CalendarError("simulated revoke failure")
        self.revoked.append(connection.account_id)

    async def link(self, *, user_id: str) -> tuple[str, str]:
        self.links += 1
        account_id = f"ca_fake_{self.links}"
        self.statuses.setdefault(account_id, "ACTIVE" if self.auto_active else "INITIATED")
        return account_id, f"https://connect.example.test/{account_id}"

    async def status(self, account_id: str) -> str:
        return self.statuses.get(account_id, "ACTIVE" if self.auto_active else "INITIATED")

    async def close(self) -> None:
        self.closed = True
