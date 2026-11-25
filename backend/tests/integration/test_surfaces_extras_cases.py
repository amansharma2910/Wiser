"""Phase 5 Should and Could items: integration cases.

Dashboard S1 (health strip), S3 (next check-in preview) and C1 (course log);
search-fallback S2 (per-provider counter) and C1 (the Exa short circuit);
slot-picker C1 (least busy days) and C2 (the calendars that count as busy).
The real app, router and worker run against Postgres, with the fake search,
calendar and model adapters.
"""

from __future__ import annotations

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
from wiser.calendar.base import BusyBlock, CalendarInfo
from wiser.models import ResearchUsage, SearchHit, TaskSlot
from wiser.research.base import SearchTransientError
from wiser.research.fake import FakeSearchAdapter
from wiser.research.ledger import SearchLedger
from wiser.research.service import Researcher
from wiser.settings_record import LiveSettings, SettingsOwner
from wiser.telemetry.base import Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import drive
from support.sessions import approve_course, pending_timers

pytestmark = pytest.mark.integration

GOOD = {"Authorization": "Bearer good"}
SCOPE = "course-under-test"


class Verifier:
    async def verify(self, token: str) -> Identity:
        return Identity(sub="user-1", email="learner@example.com")


class FakeOcten(FakeSearchAdapter):
    name = "octen"


@pytest.fixture
def octen() -> FakeOcten:
    adapter = FakeOcten()
    adapter.set_default_results([SearchHit(url="https://o1.example.org/locks", title="Locks")])
    return adapter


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


async def checkin(db) -> dict:
    [row] = await pending_timers(db, purpose="checkin")
    return row


async def connect(db, account: str = "ca_live") -> None:
    await db.execute(
        "insert into calendar_connections (id, provider, connected_account_id, "
        "composio_user_id, connected_at) values (1, 'composio', $1, 'wiser-learner', now()) "
        "on conflict (id) do update set connected_account_id = excluded.connected_account_id",
        account,
    )


# ------------------------------------------------------------ dashboard S1


class TestHealthStrip:
    async def test_the_strip_agrees_with_the_health_view(
        self, api, worker, db, clock, settings, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        strip = (await api.get("/api/dashboard/health", headers=GOOD)).json()
        health = (await api.get("/health")).json()
        assert strip["status"] == health["status"]
        assert strip["last_run"] == health["last_run"]
        assert strip["inbound"] == {"transport": "polling", "healthy": None}
        assert strip["paused"] is False and strip["paused_reason"] is None

    async def test_a_paused_course_shows_why(
        self, api, worker, db, clock, settings, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await db.execute("update courses set status = 'paused', paused_reason = 'spend'")
        strip = (await api.get("/api/dashboard/health", headers=GOOD)).json()
        assert strip["paused"] is True and strip["paused_reason"] == "spend"

    async def test_the_strip_needs_a_token(self, api):
        assert (await api.get("/api/dashboard/health")).status_code == 401


# ------------------------------------------------------------ dashboard C1


class TestCourseLog:
    async def test_the_log_is_read_from_the_course_file(
        self, api, worker, db, clock, settings, model_client, search_adapter, telemetry
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        body = (await api.get("/api/dashboard/course-log", headers=GOOD)).json()
        assert body["available"] is True
        assert any(entry["kind"] == "update" for entry in body["entries"])
        views = [p["view"] for p in telemetry.properties_for(Event.DASHBOARD_VIEW_OPENED)]
        assert "course_log" in views

    async def test_a_path_outside_the_course_files_is_never_read(
        self, api, worker, db, clock, settings, model_client, search_adapter, tmp_path
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        stray = tmp_path / "elsewhere.md"
        stray.write_text("## Update log\n\n- **x**: not yours\n", encoding="utf-8")
        await db.execute("update courses set markdown_path = $1", str(stray))
        body = (await api.get("/api/dashboard/course-log", headers=GOOD)).json()
        assert body == {"available": False, "entries": []}


# ------------------------------------------------------------ dashboard S3


class TestSettingsPreview:
    async def test_the_preview_matches_what_saving_produces_and_writes_nothing(
        self, api, worker, db, clock, settings, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        before = await checkin(db)
        events = await db.fetchval("select count(*) from events")
        change = {"values": {"checkin_fixed_slot": "20:15"}}

        preview = await api.post("/api/dashboard/settings/preview", headers=GOOD, json=change)
        assert preview.status_code == 200, preview.text
        result = preview.json()
        assert result["changed"] is True
        assert result["current"] == before["due_at"].isoformat()
        assert await db.fetchval("select count(*) from events") == events
        assert settings.checkin_fixed_slot == time(19, 0), "the live settings are untouched"

        assert (await api.post("/api/dashboard/settings", headers=GOOD, json=change)).status_code
        await drive(worker, db, clock, settings=settings)
        after = await checkin(db)
        assert after["due_at"] == datetime.fromisoformat(result["next_checkin"])
        assert after["due_at"].astimezone(UTC).time() == time(20, 15)

    async def test_an_unchanged_schedule_and_a_refusal(
        self, api, worker, db, clock, settings, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        due = (await checkin(db))["due_at"].isoformat()
        quiet = {"values": {"quiet_hours_start": "23:00", "quiet_hours_end": "06:00"}}
        result = await api.post("/api/dashboard/settings/preview", headers=GOOD, json=quiet)
        assert result.json() | {} == {
            "next_checkin": due, "current": due, "changed": False, "timezone_from": None
        }  # fmt: skip
        bad = {"values": {"checkin_fixed_slot": "23:30"}}
        refused = await api.post("/api/dashboard/settings/preview", headers=GOOD, json=bad)
        assert refused.status_code == 422
        assert refused.json()["detail"]["refusal"] == "slot_outside_window"

    async def test_a_timezone_change_keeps_today_s_check_in(
        self, api, worker, db, clock, settings, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        due = (await checkin(db))["due_at"]
        clock.set(datetime.combine(due.date(), time(8, 0), tzinfo=UTC))
        change = {"values": {"timezone": "Asia/Kolkata"}}
        result = await api.post("/api/dashboard/settings/preview", headers=GOOD, json=change)
        body = result.json()
        assert body["changed"] is False and body["next_checkin"] == due.isoformat()
        assert body["timezone_from"] == (due.date() + timedelta(days=1)).isoformat()

    async def test_a_timezone_change_re_picks_a_later_check_in_as_the_fold_will(
        self, api, worker, db, clock, settings, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        change = {"values": {"timezone": "Asia/Kolkata"}}
        preview = (
            await api.post("/api/dashboard/settings/preview", headers=GOOD, json=change)
        ).json()
        assert preview["changed"] is True
        await api.post("/api/dashboard/settings", headers=GOOD, json=change)
        await drive(worker, db, clock, settings=settings)
        [fold] = await pending_timers(db, kind="settings")
        clock.set(fold["due_at"])
        await db.execute("update timers set due_at = $1 where id = $2", clock.now(), fold["id"])
        from support.sessions import fire_timers

        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert (await checkin(db))["due_at"] == datetime.fromisoformat(preview["next_checkin"])


# ------------------------------------------------------ search-fallback S2, C1


@pytest.fixture
def researcher(search_adapter, octen, gateway, settings, clock, telemetry, alerter, db):
    return Researcher(
        search_adapter,
        gateway=gateway,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        fallback=octen,
        alerter=alerter,
        ledger=SearchLedger(db),
    )


def judge(model_client, times: int = 2) -> None:
    for _ in range(times):
        model_client.script(
            str(TaskSlot.RELEVANCE_JUDGEMENT), {"relevant": True, "reason": "relevant"}
        )


async def research(researcher):
    return await researcher.research_topic(
        course_id=SCOPE,
        budget_scope=SCOPE,
        topic_index=1,
        topic_title="Advisory locks",
        concept="Postgres",
        level="intermediate",
        goal="use them safely",
        usage=ResearchUsage(),
        seen=set(),
        domain_counts={},
    )


class TestSearchCounter:
    async def test_the_health_view_counts_calls_by_provider_over_a_day(
        self, api, researcher, search_adapter, model_client, db, clock
    ):
        await db.execute(
            "insert into search_calls (provider, fallback, outcome, created_at) "
            "values ('exa', false, 'ok', $1)",
            clock.now() - timedelta(hours=25),
        )
        search_adapter.fail_next = 1
        judge(model_client)
        await research(researcher)
        rows = await db.fetch("select provider, outcome from search_calls order by id")
        assert [(r["provider"], r["outcome"]) for r in rows][1:] == [
            ("exa", "transient"),
            ("octen", "ok"),
        ]
        assert "query" not in rows[0].keys()
        search = (await api.get("/health")).json()["search"]
        assert search == {"window_hours": 24, "exa": 0, "octen": 1, "failed": 1, "empty": 0}
        strip = (await api.get("/api/dashboard/health", headers=GOOD)).json()
        assert strip["searches"] == search


class TestShortCircuit:
    async def test_repeated_exa_errors_send_queries_straight_to_octen_for_a_while(
        self, researcher, search_adapter, octen, model_client, clock, telemetry, settings
    ):
        search_adapter.fail_forever = True
        for _ in range(settings.search_circuit_failures):
            judge(model_client, times=1)
            await research(researcher)
        assert telemetry.count(Event.SEARCH_CIRCUIT_OPENED) == 1
        exa_calls = len(search_adapter.queries)

        judge(model_client, times=1)
        await research(researcher)
        assert len(search_adapter.queries) == exa_calls, "Exa was skipped"
        last = telemetry.properties_for(Event.SEARCH_ISSUED)[-1]
        assert last["provider"] == "octen" and last["short_circuit"] is True

        clock.advance(minutes=settings.search_circuit_minutes + 1)
        judge(model_client, times=1)
        await research(researcher)
        assert len(search_adapter.queries) == exa_calls + 1, "Exa is tried again"
        assert telemetry.count(Event.SEARCH_CIRCUIT_OPENED) == 2, "and reopens at once"

    async def test_octen_s_error_propagates_while_exa_is_skipped(
        self, researcher, search_adapter, octen, model_client, settings
    ):
        search_adapter.fail_forever = True
        for _ in range(settings.search_circuit_failures):
            judge(model_client, times=1)
            await research(researcher)
        octen.fail_next = 1
        with pytest.raises(SearchTransientError):
            await research(researcher)

    async def test_an_empty_exa_answer_never_opens_it(
        self, researcher, search_adapter, model_client, telemetry, settings
    ):
        for _ in range(settings.search_circuit_failures + 1):
            search_adapter.script_results([])
            judge(model_client, times=1)
            await research(researcher)
        assert telemetry.count(Event.SEARCH_CIRCUIT_OPENED) == 0

    async def test_without_a_fallback_exa_is_never_skipped(
        self, search_adapter, gateway, settings, clock, telemetry
    ):
        alone = Researcher(
            search_adapter, gateway=gateway, settings=settings, clock=clock, telemetry=telemetry
        )
        search_adapter.fail_forever = True
        for _ in range(settings.search_circuit_failures + 1):
            with pytest.raises(SearchTransientError):
                await research(alone)
        assert len(search_adapter.queries) == settings.search_circuit_failures + 1
        assert telemetry.count(Event.SEARCH_CIRCUIT_OPENED) == 0


# ------------------------------------------------------------ slot-picker C1


class TestLeastBusyDays:
    async def _course(
        self, worker, db, clock, settings, model_client, search_adapter, days, on=True
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await db.execute("update courses set active_days = $1", days)
        settings.slot_prefer_least_busy = on
        from wiser.repository import live_course

        async with db.acquire() as conn:
            return await live_course(conn)

    def _busy(self, calendar_adapter, day, start, end):
        calendar_adapter.busy_between(
            datetime.combine(day, time(start), tzinfo=UTC),
            datetime.combine(day, time(end), tzinfo=UTC),
        )

    async def test_a_less_busy_later_day_takes_the_check_in(
        self, worker, db, clock, settings, model_client, search_adapter, calendar_adapter,
        slot_picker, telemetry,
    ):  # fmt: skip
        course = await self._course(worker, db, clock, settings, model_client, search_adapter, 5)
        await connect(db)
        first = clock.now().date() + timedelta(days=1)
        self._busy(calendar_adapter, first, 18, 20)
        self._busy(calendar_adapter, first + timedelta(1), 18, 19)
        pick = await slot_picker.next_checkin(course, now=clock.now(), purpose="next")
        assert pick.at.date() == first + timedelta(days=2)
        assert pick.source == "calendar"
        assert telemetry.properties_for(Event.SLOT_PICKED)[-1]["deferred_days"] == 2
        [busy_call] = [c for c in calendar_adapter.calls if c["op"] == "busy"][:1]
        assert busy_call["end"].date() == first + timedelta(days=2), "one call for every day"

    async def test_a_course_studied_daily_or_a_failing_calendar_keeps_the_day(
        self, worker, db, clock, settings, model_client, search_adapter, calendar_adapter,
        slot_picker,
    ):  # fmt: skip
        course = await self._course(worker, db, clock, settings, model_client, search_adapter, 7)
        await connect(db)
        first = clock.now().date() + timedelta(days=1)
        self._busy(calendar_adapter, first, 18, 20)
        pick = await slot_picker.next_checkin(course, now=clock.now(), purpose="next")
        assert pick.at.date() == first

        await db.execute("update courses set active_days = 5")
        from dataclasses import replace

        calendar_adapter.fail_next = 1
        pick = await slot_picker.next_checkin(
            replace(course, active_days=5), now=clock.now(), purpose="next"
        )
        assert pick.at.date() == first

    async def test_it_is_off_by_default(
        self, worker, db, clock, settings, model_client, search_adapter, calendar_adapter,
        slot_picker,
    ):  # fmt: skip
        assert settings.slot_prefer_least_busy is False, "off by default (user, 2026-11-25)"
        course = await self._course(
            worker, db, clock, settings, model_client, search_adapter, 5, on=False
        )
        await connect(db)
        first = clock.now().date() + timedelta(days=1)
        self._busy(calendar_adapter, first, 18, 20)
        pick = await slot_picker.next_checkin(course, now=clock.now(), purpose="next")
        assert pick.at.date() == first


# ------------------------------------------------------------ slot-picker C2


class TestBusyCalendars:
    TEAM = CalendarInfo("team@example.com", "Team", False)

    async def test_a_chosen_calendar_counts_as_busy_and_re_picks(
        self, api, worker, db, clock, settings, model_client, search_adapter, calendar_adapter,
        telemetry, caplog,
    ):  # fmt: skip
        caplog.set_level(logging.DEBUG)
        await connect(db)
        calendar_adapter.listed.append(self.TEAM)
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        before = await checkin(db)
        day = before["due_at"].astimezone(UTC).date()
        calendar_adapter.calendar_blocks["team@example.com"] = [
            BusyBlock(
                datetime.combine(day, time(18), tzinfo=UTC),
                datetime.combine(day, time(20), tzinfo=UTC),
            )
        ]

        listed = (await api.get("/api/dashboard/calendar/calendars", headers=GOOD)).json()
        assert [(c["id"], c["selected"]) for c in listed["calendars"]] == [
            ("primary", True),
            ("team@example.com", False),
        ]
        chosen = {"calendar_ids": ["primary", "team@example.com"]}
        response = await api.post("/api/dashboard/calendar/calendars", headers=GOOD, json=chosen)
        assert response.status_code == 202
        await drive(worker, db, clock, settings=settings)

        row = await db.fetchrow("select busy_calendars from calendar_connections")
        assert row["busy_calendars"] == ["primary", "team@example.com"]
        after = await checkin(db)
        assert after["due_at"].astimezone(UTC).time() >= time(20)
        [props] = telemetry.properties_for(Event.CALENDARS_CHOSEN)
        assert props == {"count": 2, "primary_included": True}
        # SP-AC-18: no calendar id or name in what call sites emitted, before
        # the scrub, nor in any log line.
        for _, raw in telemetry.raw:
            values = [str(value) for value in raw.values()]
            assert not any("team@example.com" in value for value in values), raw
            assert "Team" not in values, raw
        assert caplog.records, "the capture saw Wiser's logs"
        assert "team@example.com" not in caplog.text
        settings_view = (await api.get("/api/dashboard/settings", headers=GOOD)).json()
        assert settings_view["calendar"]["busy_calendars"] == 2

    async def test_unknown_or_no_calendars_are_refused(self, api, db, calendar_adapter):
        await connect(db)
        for ids in ([], ["nobody@example.com"]):
            response = await api.post(
                "/api/dashboard/calendar/calendars", headers=GOOD, json={"calendar_ids": ids}
            )
            assert response.status_code == 422

    async def test_choosing_needs_a_connected_calendar(self, api):
        response = await api.get("/api/dashboard/calendar/calendars", headers=GOOD)
        assert response.status_code == 409

    async def test_a_new_connection_returns_to_the_primary_calendar(
        self, api, worker, db, clock, settings, calendar_adapter
    ):
        await connect(db)
        await db.execute("update calendar_connections set busy_calendars = '{team@example.com}'")
        await api.post("/api/dashboard/calendar/connect", headers=GOOD)
        await drive(worker, db, clock, settings=settings)
        calendar_adapter.statuses["ca_fake_1"] = "ACTIVE"
        await api.get("/api/dashboard/calendar/status", headers=GOOD)
        await drive(worker, db, clock, settings=settings)
        row = await db.fetchrow("select * from calendar_connections")
        assert row["connected_account_id"] == "ca_fake_1" and row["busy_calendars"] is None
