"""The settings rule and the live holder: unit cases.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_dashboard_1.md.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from wiser.config import Settings
from wiser.schedule_rules import Schedule, SettingsInvalid, merged, schedule_of, validate_schedule
from wiser.settings_record import LiveSettings, code_matches, hash_code


def schedule(**changes) -> Schedule:
    base = Schedule(
        timezone="Europe/London",
        quiet_hours_start=time(22, 0),
        quiet_hours_end=time(8, 0),
        checkin_window_start=time(18, 0),
        checkin_window_end=time(21, 0),
        checkin_fixed_slot=time(19, 0),
    )
    return merged(base, changes) if changes else base


class TestCase3TheSharedRule:
    """DA-AC-11: one rule, refusals named, the same at startup."""

    def test_the_defaults_pass(self):
        validate_schedule(schedule())

    @pytest.mark.parametrize(
        ("changes", "refusal"),
        [
            ({"timezone": "Mars/Olympus"}, "timezone"),
            ({"checkin_fixed_slot": "21:30"}, "slot_outside_window"),
            ({"checkin_window_start": "21:00", "checkin_window_end": "23:00"}, None),
            ({"checkin_window_start": "20:00", "checkin_window_end": "19:00"}, "window_order"),
        ],
    )
    def test_each_refusal_is_named(self, changes, refusal):
        with pytest.raises(SettingsInvalid) as raised:
            validate_schedule(schedule(**changes))
        if refusal is not None:
            assert raised.value.refusal == refusal

    def test_a_window_overlapping_quiet_hours_is_refused(self):
        with pytest.raises(SettingsInvalid) as raised:
            validate_schedule(
                schedule(
                    checkin_window_start="21:00",
                    checkin_window_end="23:00",
                    checkin_fixed_slot="21:30",
                )
            )
        assert raised.value.refusal == "window_overlaps_quiet_hours"

    def test_unknown_fields_and_bad_times_are_refused(self):
        with pytest.raises(SettingsInvalid):
            merged(schedule(), {"nudge_policy_id": "x"})
        with pytest.raises(SettingsInvalid):
            merged(schedule(), {"checkin_fixed_slot": "seven"})

    def test_startup_refuses_the_same_values(self):
        with pytest.raises(ValueError, match="inside the check-in window"):
            Settings(_env_file=None, checkin_fixed_slot=time(21, 30))

    def test_the_settings_object_yields_its_schedule(self):
        settings = Settings(_env_file=None)
        assert schedule_of(settings).checkin_fixed_slot == settings.checkin_fixed_slot


class TestCase4TheHolder:
    """DA-AC-10: a pending timezone answers from its local date."""

    def test_the_old_timezone_holds_until_the_new_local_day(self):
        settings = Settings(_env_file=None, timezone="UTC")
        clock = SimpleNamespace(now=lambda: datetime(2026, 11, 25, 23, 59, tzinfo=UTC))
        holder = LiveSettings(settings, clock)
        holder.pending_timezone, holder.pending_from = "Asia/Kolkata", date(2026, 11, 26)
        assert settings.tz == ZoneInfo("UTC")
        clock.now = lambda: datetime(2026, 11, 26, 0, 0, tzinfo=UTC)
        assert settings.tz == ZoneInfo("Asia/Kolkata")

    def test_the_holder_writes_values_in_place(self):
        settings = Settings(_env_file=None)
        holder = LiveSettings(settings, SimpleNamespace(now=lambda: datetime.now(UTC)))
        holder.apply(
            {
                "timezone": "Europe/London",
                "quiet_hours_start": time(23, 0),
                "quiet_hours_end": time(7, 0),
                "checkin_window_start": time(17, 0),
                "checkin_window_end": time(20, 0),
                "checkin_fixed_slot": time(18, 0),
                "pending_timezone": None,
                "pending_timezone_from": None,
                "version": 3,
            }
        )
        assert settings.quiet_hours.start == time(23, 0)
        assert settings.tz == ZoneInfo("Europe/London")
        assert holder.version == 3


class TestLinkCodeHash:
    def test_a_code_matches_only_its_own_hash(self):
        stored = hash_code("123456")
        assert "123456" not in stored
        assert code_matches("123456", stored)
        assert not code_matches("123457", stored)
        assert not code_matches("123456", None)
