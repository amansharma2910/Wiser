"""The settings record and the settings owner: integration cases.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_dashboard_1.md.
Changes enter the inbox as internal events, exactly as the dashboard API
inserts them (ADR 0022 decision 4), and the real worker applies them.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from wiser.models import EventKind, MessageReason
from wiser.repository import insert_internal_event, insert_outbox
from wiser.schedule_names import SETTINGS_OWNER
from wiser.settings_record import LiveSettings, SettingsOwner, code_matches
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import CHAT_ID, drive, last_outbox_id, outbox_bodies
from support.sessions import approve_course, fire_timers, pending_timers

pytestmark = pytest.mark.integration


@pytest.fixture
async def live(settings, clock, db):
    holder = LiveSettings(settings, clock)
    await holder.load(db)
    return holder


@pytest.fixture
def settings_owner(settings, live, telemetry, clock):
    return SettingsOwner(settings=settings, live=live, telemetry=telemetry, clock=clock)


@pytest.fixture
def worker(
    db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner, verifier,
    settings_owner,
):  # fmt: skip
    return Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=Handler(
            planner,
            sessions,
            nudges=nudger,
            replans=replanner,
            verifier=verifier,
            settings_owner=settings_owner,
        ).handle,
    )


async def submit(db, clock, **payload) -> None:
    async with db.transaction() as conn:
        await insert_internal_event(
            conn,
            kind=EventKind.SETTINGS,
            payload={"owner": SETTINGS_OWNER, "submitted_at": clock.now().isoformat(), **payload},
            chat_id=None,
            correlation_id="test-settings",
            now=clock.now(),
        )


async def checkins(db) -> list[dict]:
    return [t for t in await pending_timers(db) if t["payload"].get("purpose") == "checkin"]


class TestCase22Precedence:
    """DA-AC-22: the row wins, the environment seeds."""

    async def test_a_missing_row_is_seeded_from_the_environment_without_an_alert(
        self, settings, clock, db, alert_sender
    ):
        await db.execute("delete from settings")
        holder = LiveSettings(settings, clock)
        await holder.load(db)
        row = await db.fetchrow("select * from settings")
        assert row["timezone"] == settings.timezone
        assert row["checkin_fixed_slot"] == settings.checkin_fixed_slot
        assert alert_sender.alerts == []

    async def test_an_existing_row_wins_over_a_different_environment(self, settings, clock, db):
        await db.execute("delete from settings")
        await db.execute(
            """
            insert into settings (timezone, quiet_hours_start, quiet_hours_end,
                checkin_window_start, checkin_window_end, checkin_fixed_slot)
            values ('Europe/London', '22:00', '08:00', '17:00', '20:00', '18:00')
            """
        )
        assert settings.timezone == "UTC"
        await LiveSettings(settings, clock).load(db)
        assert settings.timezone == "Europe/London"
        assert settings.checkin_fixed_slot == time(18, 0)
        assert settings.tz == ZoneInfo("Europe/London")

    async def test_the_debug_override_still_suppresses_quiet_hours(self, settings, clock, db):
        await db.execute("delete from settings")
        await db.execute(
            """
            insert into settings (timezone, quiet_hours_start, quiet_hours_end,
                checkin_window_start, checkin_window_end, checkin_fixed_slot)
            values ('UTC', '22:00', '08:00', '18:00', '21:00', '19:00')
            """
        )
        settings.quiet_hours_enabled = False
        await LiveSettings(settings, clock).load(db)
        assert not settings.quiet_hours.enabled


class TestCase14Unreadable:
    """DA-AC-13: an unreadable row never disables quiet hours."""

    async def test_the_environment_stays_in_force_and_one_alert_is_raised(
        self, settings, clock, alerter, alert_sender
    ):
        class Broken:
            connected = False

            def transaction(self):
                raise RuntimeError("database unavailable")

        before = settings.quiet_hours_start
        await LiveSettings(settings, clock).load(Broken(), alerter=alerter)
        assert settings.quiet_hours_start == before
        assert [str(a.alert_type) for a in alert_sender.alerts] == ["settings_unreadable"]


class TestCase9Applied:
    """DA-AC-6 and DA-AC-7: applied through the inbox, live without a restart."""

    async def test_a_change_is_applied_audited_and_live(
        self, worker, db, clock, settings, model_client, search_adapter, live
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        before = await checkins(db)
        assert len(before) == 1
        await submit(
            db,
            clock,
            action="change",
            values={"checkin_window_start": "19:00", "checkin_fixed_slot": "20:00"},
        )
        await drive(worker, db, clock, settings=settings)

        row = await db.fetchrow("select * from settings")
        assert row["version"] == 2
        assert row["checkin_fixed_slot"] == time(20, 0)
        audit = await db.fetchrow("select * from settings_changes")
        assert audit["source"] == "dashboard"
        assert audit["old_values"]["checkin_fixed_slot"] == "19:00"
        assert audit["new_values"]["checkin_fixed_slot"] == "20:00"
        # The shared object changed in place, with no restart.
        assert settings.checkin_fixed_slot == time(20, 0)
        after = await checkins(db)
        assert len(after) == 1
        assert after[0]["id"] != before[0]["id"]
        assert after[0]["due_at"].astimezone(UTC).time() == time(20, 0)

    async def test_a_change_racing_a_fired_check_in_leaves_one_check_in(
        self, worker, db, clock, settings, model_client, search_adapter, live
    ):
        """DA-AC-9, a promoted edge case."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        [pending] = await checkins(db)
        await submit(db, clock, action="change", values={"checkin_fixed_slot": "20:00"})
        clock.set(pending["due_at"])
        assert await fire_timers(db, clock) == 1
        await drive(worker, db, clock, settings=settings)

        assert await checkins(db) == []
        sessions = await db.fetchval("select count(*) from learning_sessions")
        assert sessions == 1


class TestCase10HeldMessages:
    """DA-AC-8: held messages follow the new window."""

    async def test_a_held_message_is_released_when_the_window_no_longer_covers_now(
        self, worker, db, clock, settings, live
    ):
        clock.set(datetime(2026, 11, 25, 23, 0, tzinfo=UTC))
        await submit(
            db,
            clock,
            action="change",
            values={"quiet_hours_start": "22:00", "quiet_hours_end": "08:00"},
        )
        await drive(worker, db, clock, settings=settings)
        held_until = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)
        async with db.transaction() as conn:
            outbox_id = await insert_outbox(
                conn,
                idempotency_key="held-1",
                target=str(CHAT_ID),
                body="A held message.",
                reason=MessageReason.REPLY,
                send_after=held_until,
                held_for_quiet_hours=True,
                run_id=None,
                correlation_id=None,
                now=clock.now(),
            )
        await submit(
            db,
            clock,
            action="change",
            values={"quiet_hours_start": "21:30", "quiet_hours_end": "22:45"},
        )
        await drive(worker, db, clock, settings=settings)
        send_after = await db.fetchval("select send_after from outbox where id = $1", outbox_id)
        assert send_after <= clock.now()


class TestCase12Timezone:
    """DA-AC-10, a promoted edge case: from the next local day."""

    async def test_a_timezone_change_waits_for_local_midnight_then_re_picks(
        self, worker, db, clock, settings, model_client, search_adapter, live
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        [first] = await checkins(db)
        day = first["due_at"].astimezone(UTC).date()
        midnight = datetime.combine(day, time(0), tzinfo=UTC)
        clock.set(midnight - timedelta(minutes=10))
        await submit(db, clock, action="change", values={"timezone": "Asia/Kolkata"})
        await drive(worker, db, clock, settings=settings)

        row = await db.fetchrow("select * from settings")
        assert row["timezone"] == "UTC"
        assert row["pending_timezone"] == "Asia/Kolkata"
        assert row["pending_timezone_from"] == day
        assert settings.tz == ZoneInfo("UTC"), "today ends under the old timezone"
        [fold] = await pending_timers(db, kind="settings")
        assert fold["due_at"] == midnight

        clock.set(midnight + timedelta(seconds=1))
        assert settings.tz == ZoneInfo("Asia/Kolkata")
        missed_before = await db.fetch("select id, missed from learning_sessions order by id")
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)

        row = await db.fetchrow("select * from settings")
        assert row["timezone"] == "Asia/Kolkata"
        assert row["pending_timezone"] is None
        assert settings.timezone == "Asia/Kolkata"
        [checkin] = await checkins(db)
        local = checkin["due_at"].astimezone(ZoneInfo("Asia/Kolkata"))
        assert local.time() == settings.checkin_fixed_slot
        missed_after = await db.fetch("select id, missed from learning_sessions order by id")
        assert missed_after == missed_before
        sources = await db.fetch("select source from settings_changes order by id")
        assert [r["source"] for r in sources] == ["dashboard", "fold"]


class TestCase7LinkCode:
    """DA-AC-3 (the worker's half): a code is sent and only its hash kept."""

    async def test_a_link_request_sends_a_code_and_stores_its_hash(
        self, worker, db, clock, settings, live
    ):
        after = await last_outbox_id(db)
        await submit(db, clock, action="link_request")
        await drive(worker, db, clock, settings=settings)
        [body] = await outbox_bodies(db, after=after)
        code = next(word for word in body.replace(".", " ").split() if word.isdigit())
        assert len(code) == 6
        row = await db.fetchrow("select * from telegram_link")
        assert code not in row["code_hash"]
        assert code_matches(code, row["code_hash"])
        assert (
            row["code_expires_at"] == clock.now() + timedelta(minutes=settings.link_code_minutes)
            or row["code_expires_at"] > clock.now()
        )


class TestCase20Confirmation:
    """DA-AC-20 (advisory): one confirmation, held by quiet hours."""

    async def test_a_change_is_confirmed_on_telegram_and_held_at_night(
        self, worker, db, clock, settings, live
    ):
        settings.quiet_hours_start, settings.quiet_hours_end = time(22, 0), time(8, 0)
        clock.set(datetime(2026, 11, 25, 22, 30, tzinfo=UTC))
        after = await last_outbox_id(db)
        await submit(db, clock, action="change", values={"checkin_fixed_slot": "20:00"})
        await drive(worker, db, clock, settings=settings)
        rows = await db.fetch("select body, held_for_quiet_hours from outbox where id > $1", after)
        assert len(rows) == 1
        assert "fixed check-in time" in rows[0]["body"]
        assert rows[0]["held_for_quiet_hours"] is True
