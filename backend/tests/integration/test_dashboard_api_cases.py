"""The dashboard API: integration cases.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_dashboard_1.md.
The real app and router run through ``httpx.ASGITransport``, with a fake
token verifier standing in for Supabase (token checks themselves are unit
tested against real signatures), and the real worker applies what the API
puts in the inbox.
"""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from wiser.api.app import create_app
from wiser.api.auth import AuthError, Identity
from wiser.api.dashboard import dashboard_router
from wiser.settings_record import LiveSettings, SettingsOwner
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import drive, last_outbox_id, outbox_bodies
from support.sessions import approve_course, reach_checkin, run_session

pytestmark = pytest.mark.integration

GOOD = {"Authorization": "Bearer good"}


class FakeVerifier:
    async def verify(self, token: str) -> Identity:
        if token == "good":
            return Identity(sub="user-1", email="learner@example.com")
        if token == "other":
            raise AuthError(403, "not_allowed")
        raise AuthError(401, "invalid")


@pytest.fixture
async def live(settings, clock, db):
    holder = LiveSettings(settings, clock)
    await holder.load(db)
    return holder


@pytest.fixture
def worker(
    db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner, verifier, live
):
    owner = SettingsOwner(settings=settings, live=live, telemetry=telemetry, clock=clock)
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


def make_app(db, settings, clock, ingestor, normaliser, watchdog, alerter, telemetry, verifier):
    return create_app(
        db=db,
        settings=settings,
        clock=clock,
        ingestor=ingestor,
        adapter=normaliser,
        watchdog=watchdog,
        alerter=alerter,
        dashboard=dashboard_router(
            db=db, settings=settings, clock=clock, telemetry=telemetry, verifier=verifier
        ),
    )


@pytest.fixture
async def api(db, settings, clock, ingestor, normaliser, watchdog, alerter, telemetry, live):
    app = make_app(
        db, settings, clock, ingestor, normaliser, watchdog, alerter, telemetry, FakeVerifier()
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://wiser.test") as client:
        yield client


async def link(api, worker, db, clock, settings) -> None:
    after = await last_outbox_id(db)
    assert (await api.post("/api/dashboard/link/request", headers=GOOD)).status_code == 202
    await drive(worker, db, clock, settings=settings)
    [body] = await outbox_bodies(db, after=after)
    code = next(w for w in body.replace(".", " ").split() if w.isdigit())
    response = await api.post("/api/dashboard/link/verify", headers=GOOD, json={"code": code})
    assert response.status_code == 200, response.text


class TestCase6AuthAndGate:
    """DA-AC-1 and DA-AC-4 across the routes."""

    @pytest.mark.parametrize(
        "path",
        ["/me", "/course", "/mastery", "/trend", "/history", "/read-list", "/timers", "/nudges",
         "/courses", "/settings"],
    )  # fmt: skip
    async def test_no_token_and_another_account_are_refused(self, api, path):
        assert (await api.get(f"/api/dashboard{path}")).status_code == 401
        bad = await api.get(f"/api/dashboard{path}", headers={"Authorization": "Bearer junk"})
        assert bad.status_code == 401
        other = await api.get(f"/api/dashboard{path}", headers={"Authorization": "Bearer other"})
        assert other.status_code == 403

    @pytest.mark.parametrize(
        "path", ["/course", "/mastery", "/history", "/read-list", "/timers", "/settings"]
    )
    async def test_nothing_is_shown_before_linking(self, api, path):
        response = await api.get(f"/api/dashboard{path}", headers=GOOD)
        assert response.status_code == 409
        assert response.json()["detail"] == "link_telegram_first"

    async def test_without_supabase_the_dashboard_answers_503(
        self, db, settings, clock, ingestor, normaliser, watchdog, alerter, telemetry
    ):
        app = make_app(
            db, settings, clock, ingestor, normaliser, watchdog, alerter, telemetry, None
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://wiser.test") as c:
            assert (await c.get("/api/dashboard/me", headers=GOOD)).status_code == 503
            assert (await c.get("/health")).status_code in (200, 503)


class TestCase7LinkCode:
    """DA-AC-3."""

    async def test_a_code_links_once(self, api, worker, db, clock, settings):
        assert (await api.get("/api/dashboard/me", headers=GOOD)).json()["linked"] is False
        await link(api, worker, db, clock, settings)
        assert (await api.get("/api/dashboard/me", headers=GOOD)).json()["linked"] is True
        row = await db.fetchrow("select * from telegram_link")
        assert row["code_hash"] is None and row["supabase_sub"] == "user-1"

    async def test_an_expired_code_is_refused(self, api, worker, db, clock, settings):
        after = await last_outbox_id(db)
        await api.post("/api/dashboard/link/request", headers=GOOD)
        await drive(worker, db, clock, settings=settings)
        [body] = await outbox_bodies(db, after=after)
        code = next(w for w in body.replace(".", " ").split() if w.isdigit())
        clock.advance(seconds=(settings.link_code_minutes + 1) * 60)
        response = await api.post("/api/dashboard/link/verify", headers=GOOD, json={"code": code})
        assert response.status_code == 410

    async def test_too_many_wrong_codes_lock_the_link(self, api, worker, db, clock, settings):
        after = await last_outbox_id(db)
        await api.post("/api/dashboard/link/request", headers=GOOD)
        await drive(worker, db, clock, settings=settings)
        [body] = await outbox_bodies(db, after=after)
        code = next(w for w in body.replace(".", " ").split() if w.isdigit())
        wrong = "000000" if code != "000000" else "111111"
        statuses = []
        for _ in range(settings.link_code_max_attempts):
            r = await api.post("/api/dashboard/link/verify", headers=GOOD, json={"code": wrong})
            statuses.append(r.status_code)
        assert statuses == [400] * (settings.link_code_max_attempts - 1) + [423]
        # The real code no longer works, and a new one cannot be asked for yet.
        r = await api.post("/api/dashboard/link/verify", headers=GOOD, json={"code": code})
        assert r.status_code in (400, 423)
        assert (await api.post("/api/dashboard/link/request", headers=GOOD)).status_code == 429
        clock.advance(seconds=(settings.link_code_lockout_minutes + 1) * 60)
        await link(api, worker, db, clock, settings)


class TestCase8Views:
    """DA-AC-5: every view shows the seeded course."""

    async def test_every_view_returns_the_course(
        self, api, worker, db, clock, settings, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, settings)
        await run_session(worker, db, clock, settings, model_client, topic=1)
        await link(api, worker, db, clock, settings)

        course = (await api.get("/api/dashboard/course", headers=GOOD)).json()
        assert course["course"]["concept"]
        statuses = {t["position"]: t["status"] for t in course["topics"]}
        assert statuses[1] in ("in_progress", "done")
        assert "not_started" in statuses.values()
        # PRD section 4: completion on the weekly summary's basis.
        assert course["course"]["sessions_completed"] == 1
        planned = await db.fetchval("select estimated_days from courses")
        assert course["course"]["sessions_planned"] == planned

        mastery = (await api.get("/api/dashboard/mastery", headers=GOOD)).json()
        assert sum(sum(t["bands"].values()) for t in mastery["topics"]) >= 1
        assert all("weak" in t for t in mastery["topics"])

        trend = (await api.get("/api/dashboard/trend", headers=GOOD)).json()
        assert trend["weeks"] and trend["weeks"][0]["answers"] >= 1

        history = (await api.get("/api/dashboard/history", headers=GOOD)).json()
        assert history["sessions"][0]["status"] == "completed"

        read_list = (await api.get("/api/dashboard/read-list", headers=GOOD)).json()
        assert read_list["items"] and read_list["items"][0]["url"].startswith("https://")

        timers = (await api.get("/api/dashboard/timers", headers=GOOD)).json()
        assert any(t["purpose"] == "checkin" for t in timers["timers"])

        assert (await api.get("/api/dashboard/nudges", headers=GOOD)).status_code == 200
        courses = (await api.get("/api/dashboard/courses", headers=GOOD)).json()
        assert len(courses["courses"]) == 1
        past = await api.get(
            f"/api/dashboard/history?course_id={courses['courses'][0]['id']}", headers=GOOD
        )
        assert past.status_code == 200

    async def test_a_view_does_not_wait_for_a_running_worker(
        self, api, worker, db, clock, settings, model_client, search_adapter
    ):
        """DA-AC-17: answered while the run lock is held."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await link(api, worker, db, clock, settings)
        async with db.acquire() as conn:
            held = await conn.fetchval(
                "select pg_try_advisory_lock($1)", settings.advisory_lock_key
            )
            assert held
            try:
                response = await api.get("/api/dashboard/course", headers=GOOD)
                assert response.status_code == 200
            finally:
                await conn.execute("select pg_advisory_unlock($1)", settings.advisory_lock_key)


class TestCase9Settings:
    """DA-AC-6 and DA-AC-11 through the API."""

    async def test_an_invalid_change_is_refused_with_no_event(
        self, api, worker, db, clock, settings
    ):
        await link(api, worker, db, clock, settings)
        before = await db.fetchval("select count(*) from events")
        for values, refusal in (
            ({"checkin_fixed_slot": "23:00"}, "slot_outside_window"),
            ({"timezone": "Mars/Olympus"}, "timezone"),
        ):
            r = await api.post("/api/dashboard/settings", headers=GOOD, json={"values": values})
            assert r.status_code == 422
            assert r.json()["detail"]["refusal"] == refusal
        assert await db.fetchval("select count(*) from events") == before

    async def test_a_valid_change_is_pending_then_applied(self, api, worker, db, clock, settings):
        await link(api, worker, db, clock, settings)
        current = (await api.get("/api/dashboard/settings", headers=GOOD)).json()
        r = await api.post(
            "/api/dashboard/settings",
            headers=GOOD,
            json={"values": {"checkin_fixed_slot": "20:00"}},
        )
        assert r.status_code == 202
        assert r.json()["version"] == current["version"]
        await drive(worker, db, clock, settings=settings)
        after = (await api.get("/api/dashboard/settings", headers=GOOD)).json()
        assert after["version"] == current["version"] + 1
        assert after["values"]["checkin_fixed_slot"] == "20:00"

    async def test_the_link_code_is_exempt_from_quiet_hours(self, api, worker, db, clock, settings):
        """DA-AC-3 and the ADR 0014 amendment."""
        settings.quiet_hours_start, settings.quiet_hours_end = (
            (clock.now() - timedelta(hours=1)).time(),
            (clock.now() + timedelta(hours=2)).time(),
        )
        await api.post("/api/dashboard/link/request", headers=GOOD)
        await drive(worker, db, clock, settings=settings)
        row = await db.fetchrow("select send_after, held_for_quiet_hours from outbox")
        assert row["held_for_quiet_hours"] is False
        assert row["send_after"] <= clock.now()
