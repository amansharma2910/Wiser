"""The one rule for the schedule settings (ADR 0022 decision 6).

Pure, and free of every wiser dependency except quiet hours, so configuration
can apply it to the environment seed at startup and the dashboard can apply
it to a change, with no import cycle between them (ADR 0015 decision 7).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from wiser.quiet_hours import QuietHours

SCHEDULE_FIELDS = (
    "timezone",
    "quiet_hours_start",
    "quiet_hours_end",
    "checkin_window_start",
    "checkin_window_end",
    "checkin_fixed_slot",
)


class SettingsInvalid(ValueError):
    """A combination refused by the shared rule. ``refusal`` is the reason
    the dashboard's telemetry records, never the value."""

    def __init__(self, refusal: str, message: str) -> None:
        super().__init__(message)
        self.refusal = refusal


@dataclass(frozen=True)
class Schedule:
    timezone: str
    quiet_hours_start: time
    quiet_hours_end: time
    checkin_window_start: time
    checkin_window_end: time
    checkin_fixed_slot: time

    def as_json(self) -> dict[str, str]:
        return {
            "timezone": self.timezone,
            **{
                name: getattr(self, name).strftime("%H:%M")
                for name in SCHEDULE_FIELDS
                if name != "timezone"
            },
        }


def validate_schedule(schedule: Schedule, *, quiet_hours_enabled: bool = True) -> None:
    """The one rule (ADR 0022 decision 6, ADR 0015 decision 7). Raises
    SettingsInvalid naming the first problem in plain language."""
    try:
        tz = ZoneInfo(schedule.timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise SettingsInvalid(
            "timezone", f"{schedule.timezone!r} is not a timezone Wiser recognises."
        ) from None
    start, end, slot = (
        schedule.checkin_window_start,
        schedule.checkin_window_end,
        schedule.checkin_fixed_slot,
    )
    if not start < end:
        raise SettingsInvalid("window_order", "The check-in window must start before it ends.")
    if not start <= slot < end:
        raise SettingsInvalid(
            "slot_outside_window", "The fixed check-in time must fall inside the check-in window."
        )
    if not quiet_hours_enabled:
        return
    quiet = QuietHours(start=schedule.quiet_hours_start, end=schedule.quiet_hours_end, timezone=tz)
    probe = datetime(2026, 1, 15, tzinfo=tz)
    if quiet.is_quiet(datetime.combine(probe.date(), slot, tzinfo=tz)):
        raise SettingsInvalid(
            "slot_in_quiet_hours", "The fixed check-in time falls inside quiet hours."
        )
    minute = datetime.combine(probe.date(), start, tzinfo=tz)
    finish = datetime.combine(probe.date(), end, tzinfo=tz)
    while minute < finish:
        if quiet.is_quiet(minute):
            raise SettingsInvalid(
                "window_overlaps_quiet_hours", "The check-in window overlaps quiet hours."
            )
        minute += timedelta(minutes=15)


def schedule_of(settings: Any) -> Schedule:
    return Schedule(**{name: getattr(settings, name) for name in SCHEDULE_FIELDS})


def parse_time(value: Any) -> time:
    if isinstance(value, time):
        return value
    parts = str(value).strip().split(":")
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        raise SettingsInvalid("format", f"{value!r} is not a time of day, for example 19:00.")
    try:
        return time(*(int(p) for p in parts))
    except ValueError:
        raise SettingsInvalid("format", f"{value!r} is not a time of day.") from None


def merged(current: Schedule, changes: dict[str, Any]) -> Schedule:
    """The schedule a change would produce. Unknown fields are refused."""
    unknown = set(changes) - set(SCHEDULE_FIELDS)
    if unknown:
        raise SettingsInvalid("unknown_field", f"Unknown settings: {sorted(unknown)}")
    values = {name: getattr(current, name) for name in SCHEDULE_FIELDS}
    for name, value in changes.items():
        values[name] = str(value).strip() if name == "timezone" else parse_time(value)
    return Schedule(**values)


def next_local_date(now: datetime, tz: ZoneInfo) -> date:
    return now.astimezone(tz).date() + timedelta(days=1)
