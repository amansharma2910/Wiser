"""A scripted calendar for tests (slot-picker M11).

Busy days, free gaps, failures, timeouts and revoked tokens are all scripted,
so the slot picker's fallbacks are exercised without a network call.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from wiser.calendar.base import BusyBlock, CalendarAuthError, CalendarError


class FakeCalendarAdapter:
    name = "fake"

    def __init__(self) -> None:
        self.blocks: list[BusyBlock] = []
        self.fail_with: type[Exception] | None = None
        self.fail_forever: bool = False
        self.fail_next: int = 0
        self.calls: list[dict[str, Any]] = []
        self.revoked: list[str] = []
        self.closed = False

    def busy_between(self, start: datetime, end: datetime) -> None:
        self.blocks.append(BusyBlock(start=start, end=end))

    def clear(self) -> None:
        self.blocks.clear()

    async def busy(self, *, refresh_token: str, start: datetime, end: datetime) -> list[BusyBlock]:
        self.calls.append({"op": "busy", "start": start, "end": end})
        if self.fail_forever or self.fail_next > 0:
            if not self.fail_forever:
                self.fail_next -= 1
            raise (self.fail_with or CalendarError)("simulated calendar failure")
        if refresh_token in self.revoked:
            raise CalendarAuthError("token revoked")
        return [block for block in self.blocks if block.end > start and block.start < end]

    async def revoke(self, *, refresh_token: str) -> None:
        self.calls.append({"op": "revoke"})
        self.revoked.append(refresh_token)

    async def close(self) -> None:
        self.closed = True
