"""The dashboard plan's blocking criteria the first pass left partly untested.

DA-AC-4 across every gated route, DA-AC-5's weak flag, not-recommended item
and nudge policy ids, DA-AC-7's sender hold under quiet hours changed from
the dashboard, DA-AC-9's due-timer and daylight saving variants, DA-AC-10
across a daylight saving transition over three local days, and M17's local
development fakes. The real app, router and worker run against Postgres.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from wiser.api.app import create_app
from wiser.api.auth import DEV_TOKEN, AuthError, Identity
from wiser.api.dashboard import build_dashboard_router, dashboard_router
from wiser.calendar.actions import CalendarActions, CalendarRoutes
from wiser.repository import live_course
from wiser.sender.service import Sender
from wiser.settings_record import LiveSettings, SettingsOwner
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import drive, last_outbox_id
from support.sessions import approve_course, fire_timers, pending_timers, reach_checkin, run_session

pytestmark = pytest.mark.integration

GOOD = {"Authorization": "Bearer good"}
LONDON = ZoneInfo("Europe/London")


class Verifier:
    async def verify(self, token: str) -> Identity:
        if token == "good":
            return Identity(sub="user-1", email="learner@example.com")
        raise AuthError(401, "invalid")


@pytest.fixture
async def live(settings, clock, db):
    holder = LiveSettings(settings, clock)
    await holder.load(db)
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
    db, settings, clock, ingestor, normaliser, watchdog, alerter, telemetry, live,
    calendar_adapter, course_files, slot_picker,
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
            watchdog=watchdog,
            files=course_files,
            slots=slot_picker,
        ),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://wiser.test") as client:
        yield client


async def link(db) -> None:
    await db.execute("insert into telegram_link (id, linked_at) values (1, now())")


async def checkins(db) -> list[dict]:
    return await pending_timers(db, purpose="checkin")


async def change(api, worker, db, clock, settings, **values: str) -> None:
    response = await api.post("/api/dashboard/settings", headers=GOOD, json={"values": values})
    assert response.status_code == 202, response.text
    await drive(worker, db, clock, settings=settings)


async def use_timezone(db, live, name: str) -> None:
    """Start a test in a timezone other than the fixture's UTC, as if the
    row had always held it."""
    await db.execute("update settings set timezone = $1", name)
    live.apply(await db.fetchrow("select * from settings"))


# ------------------------------------------------------------------ DA-AC-4

GATED = [
    ("GET", "/course", None),
    ("GET", "/mastery", None),
    ("GET", "/trend", None),
    ("GET", "/history", None),
    ("GET", "/read-list", None),
    ("GET", "/timers", None),
    ("GET", "/nudges", None),
    ("GET", "/courses", None),
    ("GET", "/settings", None),
    ("POST", "/settings", {"values": {"checkin_fixed_slot": "20:00"}}),
    ("POST", "/settings/preview", {"values": {"checkin_fixed_slot": "20:00"}}),
    ("GET", "/health", None),
    ("GET", "/course-log", None),
    ("POST", "/calendar/connect", None),
    ("GET", "/calendar/status", None),
    ("POST", "/calendar/disconnect", None),
    ("GET", "/calendar/calendars", None),
    ("POST", "/calendar/calendars", {"calendar_ids": ["primary"]}),
]


class TestDaAc4EveryRouteIsGated:
    """DA-AC-4 (and DA-AC-23's gate): nothing is shown or changed before linking."""

    @pytest.mark.parametrize(("method", "path", "body"), GATED)
    async def test_every_course_settings_and_calendar_route_answers_409(
        self, api, db, method, path, body
    ):
        events = await db.fetchval("select count(*) from events")
        response = await api.request(method, f"/api/dashboard{path}", headers=GOOD, json=body)
        assert response.status_code == 409, (path, response.text)
        assert response.json()["detail"] == "link_telegram_first"
        assert await db.fetchval("select count(*) from events") == events

    @pytest.mark.parametrize(("method", "path", "body"), GATED)
    async def test_and_401_without_a_token(self, api, method, path, body):
        response = await api.request(method, f"/api/dashboard{path}", json=body)
        assert response.status_code == 401


# ------------------------------------------------------------------ DA-AC-5


class TestDaAc5TheViewsShowTheRealCourse:
    async def test_weak_flags_not_recommended_items_and_nudge_policies(
        self, api, worker, db, clock, settings, model_client, search_adapter, replanner
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, settings)
        await run_session(
            worker, db, clock, settings, model_client, topic=1, bands=("wrong", "wrong")
        )
        await link(db)
        async with db.acquire() as conn:
            course = await live_course(conn)

        state = await replanner._state(course, now=clock.now())
        expected_weak = set(state["summary"].weak_topics)
        assert expected_weak, "the scenario must produce a weak topic"
        mastery = (await api.get("/api/dashboard/mastery", headers=GOOD)).json()
        shown_weak = {t["position"] for t in mastery["topics"] if t["weak"]}
        assert shown_weak == expected_weak

        item = await db.fetchrow("select id from read_list_items order by id limit 1")
        await db.execute(
            "update read_list_items set verdict = 'skip', not_recommended = true, "
            "verdict_justification = 'Thin and out of date.' where id = $1",
            item["id"],
        )
        items = (await api.get("/api/dashboard/read-list", headers=GOOD)).json()["items"]
        [skipped] = [i for i in items if i["not_recommended"]]
        assert skipped["verdict"] == "skip"
        assert skipped["verdict_justification"] == "Thin and out of date."

        await db.execute(
            """
            insert into nudges (course_id, session_index, stall_key, policy_id, level,
                                anchor_kind, anchor_day, due_at, sent_at, created_at)
            values ($1, 2, 'unstarted-2', $2, 1, 'unstarted', $3, $4, $4, $4)
            """,
            course.id,
            settings.nudge_policy_id,
            clock.now().date(),
            clock.now(),
        )
        nudges = (await api.get("/api/dashboard/nudges", headers=GOOD)).json()["nudges"]
        assert [(n["level"], n["policy_id"]) for n in nudges] == [(1, settings.nudge_policy_id)]


# ------------------------------------------------------------------ DA-AC-7


class TestDaAc7QuietHoursAreLiveForTheSender:
    async def test_a_new_message_is_held_under_the_window_set_from_the_dashboard(
        self, api, worker, db, clock, settings, live, adapter, telemetry, alerter
    ):
        await link(db)
        clock.set(datetime(2026, 11, 26, 12, 0, tzinfo=UTC))
        await change(
            api, worker, db, clock, settings, quiet_hours_start="11:00", quiet_hours_end="14:00"
        )
        assert settings.quiet_hours.is_quiet(clock.now()), "live with no restart"

        after = await last_outbox_id(db)
        await change(api, worker, db, clock, settings, checkin_fixed_slot="20:00")
        [row] = await db.fetch(
            "select send_after, held_for_quiet_hours from outbox where id > $1", after
        )
        assert row["held_for_quiet_hours"] is True
        assert row["send_after"] >= datetime(2026, 11, 26, 14, 0, tzinfo=UTC)

        sender = Sender(
            db, adapter, settings=settings, clock=clock, telemetry=telemetry, alerter=alerter
        )
        while await sender.run_once():
            pass
        assert adapter.sent == [], "nothing Wiser starts is sent inside the new window"
        clock.set(datetime(2026, 11, 26, 14, 30, tzinfo=UTC))
        while await sender.run_once():
            pass
        assert any("settings were updated" in m.body for m in adapter.sent)


# ------------------------------------------------------------------ DA-AC-9


class TestDaAc9OneCheckInWhenTheTimerIsDue:
    async def _due_change(self, api, worker, db, clock, settings, model_client, search_adapter):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await link(db)
        [pending] = await checkins(db)
        clock.set(pending["due_at"])
        # Due, not yet fired: the change is applied first.
        await change(api, worker, db, clock, settings, checkin_fixed_slot="20:00")
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        clock.set(pending["due_at"] + timedelta(hours=1, minutes=1))
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        return pending

    async def test_a_change_applied_while_the_check_in_is_due_leaves_one(
        self, api, worker, db, clock, settings, model_client, search_adapter
    ):
        pending = await self._due_change(
            api, worker, db, clock, settings, model_client, search_adapter
        )
        delivered = await db.fetch("select first_delivered_at from learning_sessions")
        assert len(delivered) == 1
        at = delivered[0]["first_delivered_at"].astimezone(settings.tz)
        assert at.date() == pending["due_at"].astimezone(settings.tz).date()
        assert at.time() >= time(20, 0), "at a time valid under the new settings"

    async def test_and_in_a_timezone_on_its_daylight_saving_day(
        self, api, worker, db, clock, settings, model_client, search_adapter, live
    ):
        clock.set(datetime(2026, 10, 24, 12, 0, tzinfo=UTC))
        await use_timezone(db, live, "Europe/London")
        pending = await self._due_change(
            api, worker, db, clock, settings, model_client, search_adapter
        )
        assert pending["due_at"].astimezone(LONDON).date() == datetime(2026, 10, 25).date()
        delivered = await db.fetch("select first_delivered_at from learning_sessions")
        assert len(delivered) == 1
        local = delivered[0]["first_delivered_at"].astimezone(LONDON)
        assert local.date() == datetime(2026, 10, 25).date()
        assert local.time() >= time(20, 0)


# ----------------------------------------------------------------- DA-AC-10


class TestDaAc10TimezoneAcrossDaylightSaving:
    async def test_a_change_at_23_50_into_a_transition_day_keeps_every_study_day(
        self, api, worker, db, clock, settings, model_client, search_adapter
    ):
        """Changed to Europe/London at 23:50 local on 2026-10-24; London leaves
        summer time at 01:00 UTC on 2026-10-25. Three local days follow."""
        clock.set(datetime(2026, 10, 24, 12, 0, tzinfo=UTC))
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await link(db)
        clock.set(datetime(2026, 10, 24, 23, 50, tzinfo=UTC))
        await change(api, worker, db, clock, settings, timezone="Europe/London")
        row = await db.fetchrow("select * from settings")
        assert row["timezone"] == "UTC" and row["pending_timezone"] == "Europe/London"
        missed_before = await db.fetch("select id, missed from learning_sessions order by id")

        clock.set(datetime(2026, 10, 25, 0, 0, 1, tzinfo=UTC))
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert (await db.fetchval("select timezone from settings")) == "Europe/London"

        for topic in (1, 2, 3):
            await reach_checkin(worker, db, clock, settings)
            await run_session(worker, db, clock, settings, model_client, topic=topic)

        rows = await db.fetch(
            "select session_index, first_delivered_at, missed from learning_sessions "
            "order by session_index"
        )
        local = [r["first_delivered_at"].astimezone(LONDON) for r in rows]
        days = [moment.date() for moment in local]
        assert days == [
            datetime(2026, 10, 25).date(),
            datetime(2026, 10, 26).date(),
            datetime(2026, 10, 27).date(),
        ], "one check-in per local day, none lost or doubled"
        slots = {moment.replace(second=0, microsecond=0).time() for moment in local}
        assert slots == {settings.checkin_fixed_slot}, "at the slot in local time"
        assert [r["missed"] for r in rows] == [False, False, False]
        assert missed_before == []


# --------------------------------------------------------------------- M17


class TestM17LocalDevelopmentFakes:
    async def test_the_dev_switch_serves_the_dashboard_with_no_network(
        self, db, settings, clock, telemetry, ingestor, normaliser, watchdog, alerter, live,
        worker,
    ):  # fmt: skip
        settings.dashboard_fakes = True
        settings.dashboard_email = "dev@example.com"
        settings.composio_api_key = ""
        settings.supabase_url = ""
        router = build_dashboard_router(
            settings, db=db, clock=clock, telemetry=telemetry, watchdog=watchdog
        )
        app = create_app(
            db=db,
            settings=settings,
            clock=clock,
            ingestor=ingestor,
            adapter=normaliser,
            watchdog=watchdog,
            alerter=alerter,
            dashboard=router,
        )
        dev = {"Authorization": f"Bearer {DEV_TOKEN}"}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://wiser.test") as c:
            me = await c.get("/api/dashboard/me", headers=dev)
            assert me.status_code == 200 and me.json()["email"] == "dev@example.com"
            assert (await c.get("/api/dashboard/me", headers=GOOD)).status_code == 401
            await link(db)
            connect = await c.post("/api/dashboard/calendar/connect", headers=dev)
            assert connect.status_code == 200
            assert connect.json()["redirect_url"].startswith("https://connect.example.test/")
            await drive(worker, db, clock, settings=settings)
            await c.get("/api/dashboard/calendar/status", headers=dev)
        events = await db.fetch("select payload from events order by id")
        actions = [e["payload"]["action"] for e in events]
        assert actions == ["calendar_pending", "calendar_connected"], "the fake connects at once"
