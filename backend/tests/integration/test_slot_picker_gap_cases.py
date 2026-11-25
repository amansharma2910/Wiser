"""Slot picker v2: the blocking criteria the first test pass left partial.

SP-AC-4's timeout path, SP-AC-10's scan for token fields after a real
Composio connection (replacing the scan deleted with the token cipher), and
SP-AC-15's fire-time re-check when nothing later fits, when the calendar
errors, and when it times out. Numbering follows QA section 12 of
docs/plans/implementation_plan_slot-picker_2.md.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import httpx
import pytest

from wiser.api.app import create_app
from wiser.api.auth import Identity
from wiser.api.dashboard import dashboard_router
from wiser.calendar.actions import CalendarActions, CalendarRoutes
from wiser.calendar.base import CalendarError, CalendarTimeoutError
from wiser.calendar.composio import ComposioCalendarAdapter
from wiser.repository import ALL_TABLES, live_course
from wiser.settings_record import LiveSettings, SettingsOwner
from wiser.telemetry.base import Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import drive, last_outbox_id, said
from support.sessions import approve_course, fire_timers, pending_timers

pytestmark = pytest.mark.integration

GOOD = {"Authorization": "Bearer good"}
ACCESS = "ya29.SECRET-ACCESS-TOKEN-VALUE"
REFRESH = "1//SECRET-REFRESH-TOKEN-VALUE"


@pytest.fixture
def worker(db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner, verifier):
    return Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=Handler(
            planner, sessions, nudges=nudger, replans=replanner, verifier=verifier
        ).handle,
    )


async def connect(db, clock) -> None:
    await db.execute(
        "insert into calendar_connections (id, provider, connected_account_id, "
        "composio_user_id, connected_at) values (1, 'composio', 'ca_live', 'wiser-learner', $1)",
        clock.now(),
    )


# ------------------------------------------------------------- SP-AC-4


class TestATimeoutFallsBack:
    async def test_a_slow_calendar_gives_the_fixed_slot_with_reason_timeout(
        self, worker, db, clock, settings, model_client, search_adapter, calendar_adapter,
        slot_picker, telemetry,
    ):  # fmt: skip
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await connect(db, clock)
        calendar_adapter.fail_forever = True
        calendar_adapter.fail_with = CalendarTimeoutError
        async with db.acquire() as conn:
            course = await live_course(conn)
        day = clock.now().date() + timedelta(days=2)
        pick = await slot_picker.pick_on(course, day, purpose="next")

        assert (pick.source, pick.reason) == ("fixed", "timeout")
        assert pick.at.astimezone(UTC).time() == settings.checkin_fixed_slot
        assert pick.reconnect is False, "a timeout never asks the learner to reconnect"
        failed = telemetry.properties_for(Event.CALENDAR_CALL_FAILED)
        assert failed[-1]["error_class"] == "CalendarTimeoutError"
        assert telemetry.properties_for(Event.SLOT_PICKED)[-1]["fallback_reason"] == "timeout"

    async def test_a_timeout_at_scheduling_still_schedules_the_check_in(
        self, worker, db, clock, settings, model_client, search_adapter, calendar_adapter
    ):
        await connect(db, clock)
        calendar_adapter.fail_forever = True
        calendar_adapter.fail_with = CalendarTimeoutError
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        [timer] = await pending_timers(db, purpose="checkin")
        assert timer["payload"]["slot_source"] == "fixed"
        assert timer["due_at"].astimezone(UTC).time() == settings.checkin_fixed_slot


# ------------------------------------------------------------ SP-AC-15


class TestTheFireTimeRecheckProceeds:
    async def _planned(self, worker, db, clock, settings, model_client, search_adapter):
        await connect(db, clock)
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        [timer] = await pending_timers(db, purpose="checkin")
        return timer["due_at"]

    async def _fire(self, worker, db, clock, settings, planned) -> int:
        clock.set(planned)
        mark = await last_outbox_id(db)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        return mark

    async def test_with_no_later_fit_the_check_in_goes_at_the_planned_slot(
        self, worker, db, clock, settings, model_client, search_adapter, calendar_adapter
    ):
        planned = await self._planned(worker, db, clock, settings, model_client, search_adapter)
        day = planned.astimezone(UTC).date()
        # Busy from the planned slot to the window's end: nothing later fits.
        calendar_adapter.busy_between(planned, datetime.combine(day, time(21), tzinfo=UTC))
        calls = len(calendar_adapter.calls)
        mark = await self._fire(worker, db, clock, settings, planned)
        assert len(calendar_adapter.calls) > calls, "the re-check asked the calendar"
        assert await said(db, "Day 1 of", after=mark)
        assert not [t for t in await pending_timers(db, purpose="checkin") if t["due_at"] > planned]

    @pytest.mark.parametrize("failure", [CalendarError, CalendarTimeoutError])
    async def test_a_failing_recheck_proceeds_at_the_planned_slot(
        self, worker, db, clock, settings, model_client, search_adapter, calendar_adapter,
        failure,
    ):  # fmt: skip
        planned = await self._planned(worker, db, clock, settings, model_client, search_adapter)
        calendar_adapter.fail_forever = True
        calendar_adapter.fail_with = failure
        calls = len(calendar_adapter.calls)
        mark = await self._fire(worker, db, clock, settings, planned)
        assert len(calendar_adapter.calls) > calls, "the re-check asked the calendar"
        assert await said(db, "Day 1 of", after=mark)

    async def test_a_moved_check_in_never_lands_in_quiet_hours(
        self, worker, db, clock, settings, model_client, search_adapter, calendar_adapter,
        slot_picker,
    ):  # fmt: skip
        """Quiet hours from 21:00: the only later gap would run past the
        window into them, so the re-check keeps the planned slot."""
        settings.quiet_hours_start = time(21, 0)
        settings.quiet_hours_end = time(8, 0)
        planned = await self._planned(worker, db, clock, settings, model_client, search_adapter)
        day = planned.astimezone(UTC).date()
        calendar_adapter.busy_between(
            datetime.combine(day, time(18), tzinfo=UTC),
            datetime.combine(day, time(20, 45), tzinfo=UTC),
        )
        async with db.acquire() as conn:
            course = await live_course(conn)
        moved = await slot_picker.recheck(course, planned_at=planned, now=planned)
        assert moved is None
        calendar_adapter.clear()
        calendar_adapter.busy_between(
            datetime.combine(day, time(18), tzinfo=UTC),
            datetime.combine(day, time(19, 30), tzinfo=UTC),
        )
        moved = await slot_picker.recheck(course, planned_at=planned, now=planned)
        assert moved is not None
        assert not settings.quiet_hours.is_quiet(moved.at)
        assert moved.at + timedelta(minutes=course.minutes_per_day) <= datetime.combine(
            day, time(21), tzinfo=UTC
        )


# ------------------------------------------------------------ SP-AC-10


class Verifier:
    async def verify(self, token: str) -> Identity:
        return Identity(sub="user-1", email="learner@example.com")


def composio_handler(calls: list[str]):
    """Composio as it answers, with token fields in the account body."""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        path = request.url.path
        if path.endswith("/connected_accounts/link"):
            return httpx.Response(
                200,
                json={
                    "connected_account_id": "ca_tok",
                    "redirect_url": "https://connect.composio.test/x",
                },
            )
        if path.endswith("/connected_accounts/ca_tok") and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": "ca_tok",
                    "status": "ACTIVE",
                    "data": {"access_token": ACCESS, "refresh_token": REFRESH, "expires_in": 3599},
                    "state": {"val": {"access_token": ACCESS, "refresh_token": REFRESH}},
                },
            )
        if "/tools/execute/" in path:
            data = {"calendars": {"primary": {"busy": []}}}
            return httpx.Response(200, json={"successful": True, "data": json.dumps(data)})
        return httpx.Response(404)

    return handler


class TestNoTokenIsKept:
    @pytest.fixture
    def composio_calls(self) -> list[str]:
        return []

    @pytest.fixture
    def calendar_adapter(self, composio_calls):
        client = httpx.AsyncClient(transport=httpx.MockTransport(composio_handler(composio_calls)))
        return ComposioCalendarAdapter(
            "composio-key", auth_config_id="ac_1", base_url="https://composio.test", client=client
        )

    @pytest.fixture
    async def live(self, settings, clock, db):
        holder = LiveSettings(settings, clock)
        await holder.load(db)
        await db.execute("insert into telegram_link (id, linked_at) values (1, now())")
        return holder

    @pytest.fixture
    def worker(
        self, db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner,
        verifier, live, calendar_adapter,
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
        self, db, settings, clock, ingestor, normaliser, watchdog, alerter, telemetry, live,
        calendar_adapter,
    ):  # fmt: skip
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

    async def test_an_account_response_with_tokens_leaves_no_token_anywhere(
        self, api, worker, db, clock, settings, model_client, search_adapter, telemetry,
        composio_calls, caplog,
    ):  # fmt: skip
        with caplog.at_level(logging.DEBUG):
            await approve_course(worker, db, clock, settings, model_client, search_adapter)
            await api.post("/api/dashboard/calendar/connect", headers=GOOD)
            await drive(worker, db, clock, settings=settings)
            for _ in range(2):
                await api.get("/api/dashboard/calendar/status", headers=GOOD)
            await drive(worker, db, clock, settings=settings)

        row = await db.fetchrow("select * from calendar_connections")
        assert row["connected_account_id"] == "ca_tok"
        assert telemetry.raw, "there was telemetry to scan"
        assert any(r.name.startswith("wiser") for r in caplog.records), "logs were captured"
        assert "GET /api/v3.1/connected_accounts/ca_tok" in composio_calls
        assert any("GOOGLECALENDAR_FREE_BUSY_QUERY" in c for c in composio_calls), "a pick ran"

        dumped = []
        for table in ALL_TABLES:
            rows = await db.fetch(f"select row_to_json(t)::text as j from {table} t")  # noqa: S608
            dumped += [r["j"] for r in rows]
        everything = {
            "row": json.dumps(dict(row), default=str),
            "tables": "\n".join(dumped),
            # Every record's attributes, so a token in a structured extra
            # field is caught as well as one in the message.
            "logs": caplog.text + "\n".join(repr(r.__dict__) for r in caplog.records),
            "telemetry": json.dumps(telemetry.raw, default=str),
        }
        for where, text in everything.items():
            assert ACCESS not in text, where
            assert REFRESH not in text, where
            assert "access_token" not in text and "refresh_token" not in text, where
