"""The slot picker: when each check-in is sent.

ADR 0015 and the slot-picker plan. Slot choice is a pure function of the free
and busy result, the preferred window, the fixed slot and the day's minutes
(decision 5), so almost all of it is unit-tested with constructed busy
blocks. The service around it does the one thing the function cannot: ask the
calendar, and fall back to the fixed slot whenever the calendar cannot answer
(PRD decision 4). The course never waits on the calendar.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from wiser.calendar.base import (
    BusyBlock,
    CalendarAdapter,
    CalendarAuthError,
    CalendarConnection,
    CalendarError,
    CalendarTimeoutError,
)
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.logging import get_logger
from wiser.models import CourseRecord
from wiser.repository import calendar_connection, checkin_dates
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

# A snooze looks for a slot at least this far ahead, so "later" never means
# "in a minute".
SNOOZE_LEAD = timedelta(minutes=30)


@dataclass(frozen=True)
class Pick:
    at: datetime
    source: str  # "calendar" or "fixed"
    reason: str  # "none", "not_connected", "no_free_fit", "error", "timeout", "connection_invalid"
    reconnect: bool = False


# ----------------------------------------------------------- pure arithmetic


def next_study_day(after: date, delivered: list[date], active_days: int) -> date:
    """ADR 0006 parameter 26. The next calendar day, unless the trailing
    seven days already hold as many check-ins as the course's active days.

    Needs no weekday names, and works with a sliding schedule: a day lost to
    a held session simply leaves room in a later window.
    """
    days = max(min(active_days, 7), 1)
    candidate = after + timedelta(days=1)
    while True:
        window = sum(1 for day in delivered if candidate - timedelta(days=6) <= day < candidate)
        if window < days:
            return candidate
        candidate += timedelta(days=1)


def _at(day: date, moment: time, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, moment, tzinfo=tz)


def free_fit(
    day: date,
    busy: list[BusyBlock],
    *,
    window_start: time,
    window_end: time,
    minutes: int,
    tz: ZoneInfo,
    not_before: datetime | None = None,
) -> datetime | None:
    """M3. The first free gap inside the window at least ``minutes`` long.

    Busy blocks may overlap, touch, or run past either edge of the window.
    A gap of exactly the course's minutes is taken (SP-AC-2).
    """
    start = _at(day, window_start, tz)
    end = _at(day, window_end, tz)
    cursor = start if not_before is None else max(start, not_before)
    need = timedelta(minutes=minutes)
    for block in sorted(busy, key=lambda block: block.start):
        if block.end <= cursor:
            continue
        if block.start >= end:
            break
        if block.start - cursor >= need:
            return cursor
        cursor = max(cursor, block.end)
    if end - cursor >= need:
        return cursor
    return None


def fixed_slot(day: date, slot: time, tz: ZoneInfo) -> datetime:
    return _at(day, slot, tz)


# ------------------------------------------------------------------ service


class SlotPicker:
    def __init__(
        self,
        *,
        db: Database,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
        calendar: CalendarAdapter | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._telemetry = telemetry
        self._calendar = calendar

    @property
    def tz(self) -> ZoneInfo:
        return self._settings.tz

    async def first_checkin(self, course: CourseRecord, *, now: datetime) -> Pick:
        """M6 and SE-AC-1. The first check-in is on the course's start date,
        which the planner sets to the day after approval in local time (fix
        course-dates-anchored-at-planning-start, superseding the separate
        calculation ADR 0011 decision 8 first made here). Reading the stored
        date is what keeps session 1's planned date and its delivery on the
        same day. Only a start already in the past, from a long backlog, falls
        back to the next local day."""
        today = now.astimezone(self.tz).date()
        day = course.start_date if course.start_date >= today else today + timedelta(days=1)
        return await self.pick_on(course, day, purpose="first")

    async def next_checkin(self, course: CourseRecord, *, now: datetime, purpose: str) -> Pick:
        """The next study day after today, through the weekly quota."""
        async with self._db.acquire() as conn:
            delivered = [
                instant.astimezone(self.tz).date()
                for instant in await checkin_dates(conn, course.id)
            ]
        today = now.astimezone(self.tz).date()
        day = next_study_day(today, delivered, course.active_days)
        return await self.pick_on(course, day, purpose=purpose)

    async def later_today(self, course: CourseRecord, *, now: datetime) -> Pick | None:
        """M6's snooze. A free fit later today, or None so the caller falls
        back to the next study day (SP-AC-8)."""
        today = now.astimezone(self.tz).date()
        not_before = now + SNOOZE_LEAD
        busy, source, reason, reconnect = await self._busy_on(course, today)
        if source == "calendar":
            fit = free_fit(
                today,
                busy,
                window_start=self._settings.checkin_window_start,
                window_end=self._settings.checkin_window_end,
                minutes=course.minutes_per_day,
                tz=self.tz,
                not_before=not_before,
            )
            if fit is not None:
                return self._picked(Pick(fit, "calendar", "none", reconnect), "snooze")
        slot = fixed_slot(today, self._settings.checkin_fixed_slot, self.tz)
        if slot >= not_before:
            reason = reason if source == "fixed" else "no_free_fit"
            return self._picked(Pick(slot, "fixed", reason, reconnect), "snooze")
        return None

    async def recheck(
        self, course: CourseRecord, *, planned_at: datetime, now: datetime
    ) -> Pick | None:
        """Slot-picker S1, a Must since 2026-11-21. At fire time, a slot that
        has become busy moves to the next free fit that day. A re-check that
        fails, or finds nothing better, keeps the planned slot (SP-AC-15)."""
        day = planned_at.astimezone(self.tz).date()
        busy, source, _, reconnect = await self._busy_on(course, day)
        if source != "calendar":
            return None
        minutes = timedelta(minutes=course.minutes_per_day)
        if not any(b.start < planned_at + minutes and b.end > planned_at for b in busy):
            return None
        fit = free_fit(
            day,
            busy,
            window_start=self._settings.checkin_window_start,
            window_end=self._settings.checkin_window_end,
            minutes=course.minutes_per_day,
            tz=self.tz,
            not_before=max(now, planned_at),
        )
        if fit is None or fit <= planned_at:
            return None
        pick = Pick(fit, "calendar", "none", reconnect)
        self._telemetry.emit(
            Event.SLOT_PICKED,
            {
                "course_id": course.id,
                "purpose": "recheck",
                "source": "calendar",
                "fallback_reason": "none",
                "moved": True,
            },
        )
        return pick

    async def pick_on(
        self,
        course: CourseRecord,
        day: date,
        *,
        purpose: str,
        not_before: datetime | None = None,
    ) -> Pick:
        """A slot on ``day``. ``not_before`` keeps a pick out of the past
        (ADR 0018 decision 5); the fixed slot is returned as is, and a caller
        that needs it in the future checks."""
        busy, source, reason, reconnect = await self._busy_on(course, day)
        if source == "calendar":
            fit = free_fit(
                day,
                busy,
                window_start=self._settings.checkin_window_start,
                window_end=self._settings.checkin_window_end,
                minutes=course.minutes_per_day,
                tz=self.tz,
                not_before=not_before,
            )
            if fit is not None:
                return self._picked(Pick(fit, "calendar", "none", reconnect), purpose)
            reason = "no_free_fit"
        slot = fixed_slot(day, self._settings.checkin_fixed_slot, self.tz)
        return self._picked(Pick(slot, "fixed", reason, reconnect), purpose)

    async def _busy_on(
        self, course: CourseRecord, day: date
    ) -> tuple[list[BusyBlock], str, str, bool]:
        """Busy blocks for the window on ``day``, or why there are none.

        Returns (blocks, "calendar" or "fixed", fallback reason, whether the
        learner should be asked to reconnect). Every failure path ends in the
        fixed slot; none of them raises (SP-AC-3, SP-AC-4, SP-AC-5).
        """
        if self._calendar is None:
            return [], "fixed", "not_connected", False
        async with self._db.acquire() as conn:
            row = await calendar_connection(conn)
        if row is None:
            return [], "fixed", "not_connected", False
        reconnect = row["reconnect_requested_at"] is None
        if not row["connected_account_id"]:
            # ADR 0023 decision 5. A row with no connected account is a
            # connection to repair: a v1 token dropped by migration 0006, or
            # a Composio connection that reached a terminal status.
            return [], "fixed", "connection_invalid", reconnect
        connection = CalendarConnection(
            account_id=row["connected_account_id"],
            user_id=row["composio_user_id"] or self._settings.composio_user_id,
        )
        start = _at(day, self._settings.checkin_window_start, self.tz)
        end = _at(day, self._settings.checkin_window_end, self.tz)
        began = self._clock.now()
        try:
            blocks = await self._calendar.busy(connection=connection, start=start, end=end)
        except CalendarAuthError as exc:
            self._failed(type(exc).__name__, self._elapsed_ms(began))
            return [], "fixed", "connection_invalid", reconnect
        except CalendarTimeoutError as exc:
            self._failed(type(exc).__name__, self._elapsed_ms(began))
            return [], "fixed", "timeout", False
        except CalendarError as exc:
            self._failed(type(exc).__name__, self._elapsed_ms(began))
            return [], "fixed", "error", False
        return blocks, "calendar", "none", False

    def _elapsed_ms(self, began: datetime) -> int:
        return int((self._clock.now() - began).total_seconds() * 1000)

    def _failed(self, error_class: str, latency_ms: int) -> None:
        log.warning("calendar call failed", extra={"error_class": error_class})
        self._telemetry.emit(
            Event.CALENDAR_CALL_FAILED, {"error_class": error_class, "latency_ms": latency_ms}
        )

    def _picked(self, pick: Pick, purpose: str) -> Pick:
        self._telemetry.emit(
            Event.SLOT_PICKED,
            {
                "purpose": purpose,
                "source": pick.source,
                "fallback_reason": pick.reason,
                "moved": False,
            },
        )
        return pick
