"""The calendar connection through Composio: integration cases.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_dashboard_1.md
(cases 15 and 16) and slot-picker v2. The dashboard API starts and polls the
connection, the worker writes it, and the slot picker reads it, with the fake
calendar adapter standing in for Composio.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, time
from pathlib import Path

import httpx
import pytest

from wiser.api.app import create_app
from wiser.api.auth import Identity
from wiser.api.dashboard import dashboard_router
from wiser.calendar.actions import CalendarActions, CalendarRoutes
from wiser.session import copy as say
from wiser.settings_record import LiveSettings, SettingsOwner
from wiser.telemetry.base import Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import drive, outbox_bodies
from support.sessions import approve_course, pending_timers

pytestmark = pytest.mark.integration

GOOD = {"Authorization": "Bearer good"}


class Verifier:
    async def verify(self, token: str) -> Identity:
        return Identity(sub="user-1", email="learner@example.com")


@pytest.fixture
async def live(settings, clock, db):
    holder = LiveSettings(settings, clock)
    await holder.load(db)
    await db.execute("insert into telegram_link (id, linked_at) values (1, now())")
    return holder


@pytest.fixture
def worker(
    db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner, verifier,
    live, calendar_adapter,
):  # fmt: skip
    owner = SettingsOwner(
        settings=settings,
        live=live,
        telemetry=telemetry,
        clock=clock,
        calendar=CalendarActions(
            adapter=calendar_adapter,
            db=db,
            telemetry=telemetry,
            alerter=alerter,
            user_id=settings.composio_user_id,
        ),
    )
    return Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=Handler(
            planner, sessions, nudges=nudger, replans=replanner, verifier=verifier,
            settings_owner=owner,
        ).handle,
    )  # fmt: skip


@pytest.fixture
async def api(
    db, settings, clock, ingestor, normaliser, watchdog, alerter, telemetry, live, calendar_adapter
):
    routes = CalendarRoutes(
        adapter=calendar_adapter, db=db, telemetry=telemetry, user_id=settings.composio_user_id
    )
    app = create_app(
        db=db,
        settings=settings,
        clock=clock,
        ingestor=ingestor,
        adapter=normaliser,
        watchdog=watchdog,
        alerter=alerter,
        dashboard=dashboard_router(
            db=db,
            settings=settings,
            clock=clock,
            telemetry=telemetry,
            verifier=Verifier(),
            calendar=routes,
        ),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://wiser.test") as client:
        yield client


async def state(api) -> str:
    return (await api.get("/api/dashboard/settings", headers=GOOD)).json()["calendar"]["state"]


class TestCase15Connect:
    """DA-AC-14: connect, poll twice, connected once, and the check-in re-picked."""

    async def test_an_active_connection_is_applied_once_and_re_picks(
        self, api, worker, db, clock, settings, model_client, search_adapter, calendar_adapter,
        telemetry,
    ):  # fmt: skip
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        [before] = [t for t in await pending_timers(db) if t["payload"]["purpose"] == "checkin"]
        assert before["payload"]["slot_source"] == "fixed"
        day = before["due_at"].astimezone(UTC).date()
        # The fixed slot's hour is busy on the calendar, so a calendar pick moves.
        calendar_adapter.busy_between(
            datetime.combine(day, time(18, 0), tzinfo=UTC),
            datetime.combine(day, time(19, 30), tzinfo=UTC),
        )

        response = await api.post("/api/dashboard/calendar/connect", headers=GOOD)
        assert response.json()["redirect_url"].startswith("https://")
        await drive(worker, db, clock, settings=settings)
        assert await state(api) == "pending"

        calendar_adapter.statuses["ca_fake_1"] = "ACTIVE"
        for _ in range(2):
            await api.get("/api/dashboard/calendar/status", headers=GOOD)
        await drive(worker, db, clock, settings=settings)

        row = await db.fetchrow("select * from calendar_connections")
        assert row["connected_account_id"] == "ca_fake_1"
        assert row["pending_account_id"] is None
        assert await state(api) == "connected"
        assert telemetry.count(Event.CALENDAR_CONNECTED) == 1
        [after] = [t for t in await pending_timers(db) if t["payload"]["purpose"] == "checkin"]
        assert after["payload"]["slot_source"] == "calendar"
        assert after["due_at"].astimezone(UTC).time() >= time(19, 30)

    async def test_a_terminal_status_clears_the_pending_connection(
        self, api, worker, db, clock, settings, calendar_adapter
    ):
        await api.post("/api/dashboard/calendar/connect", headers=GOOD)
        await drive(worker, db, clock, settings=settings)
        calendar_adapter.statuses["ca_fake_1"] = "FAILED"
        await api.get("/api/dashboard/calendar/status", headers=GOOD)
        await drive(worker, db, clock, settings=settings)
        row = await db.fetchrow("select * from calendar_connections")
        assert row["pending_account_id"] is None and row["connected_account_id"] is None


class TestCase15Disconnect:
    """DA-AC-15: the row is cleared whatever Composio does."""

    async def test_a_failed_remote_revoke_still_stops_use_and_alerts_once(
        self, api, worker, db, clock, settings, calendar_adapter, alert_sender
    ):
        await db.execute(
            "insert into calendar_connections (id, provider, connected_account_id, "
            "composio_user_id, connected_at) "
            "values (1, 'composio', 'ca_live', 'wiser-learner', now())"
        )
        calendar_adapter.revoke_fails = True
        assert (
            await api.post("/api/dashboard/calendar/disconnect", headers=GOOD)
        ).status_code == 202
        await drive(worker, db, clock, settings=settings)
        assert await db.fetchval("select count(*) from calendar_connections") == 0
        assert await state(api) == "not_connected"
        revokes = [a for a in alert_sender.alerts if str(a.alert_type) == "calendar_revoke_failed"]
        assert len(revokes) == 1


class TestCase16MigratedConnection:
    """DA-AC-16: a v1 connection reads as needing reconnection, asked once."""

    async def test_a_row_without_an_account_falls_back_and_asks_once(
        self, api, worker, db, clock, settings, model_client, search_adapter, calendar_adapter
    ):
        await db.execute(
            "insert into calendar_connections (id, provider, connected_at) "
            "values (1, 'composio', now())"
        )
        assert await state(api) == "needs_reconnecting"
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        [checkin] = [t for t in await pending_timers(db) if t["payload"]["purpose"] == "checkin"]
        assert checkin["payload"]["slot_source"] == "fixed"
        bodies = await outbox_bodies(db)
        assert sum(say.CALENDAR_RECONNECT in body for body in bodies) == 1
        assert "dashboard" in say.CALENDAR_RECONNECT
        assert calendar_adapter.calls == []
