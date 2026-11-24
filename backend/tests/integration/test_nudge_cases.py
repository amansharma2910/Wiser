"""Nudge policy integration cases.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_nudge-policy_1.md,
with the shared Phase 4 cases P4-AC-1 and P4-AC-3 it holds. The real worker
and router with all three Phase 4 owners, fakes for every vendor, real
Postgres, and the manual clock moved across local days.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest

from wiser.models import TaskSlot
from wiser.nudge.policy import UnknownPolicyError
from wiser.nudge.service import Nudger
from wiser.repository import insert_timer
from wiser.telemetry.base import FORBIDDEN_PROPERTIES, Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import drive, inject, last_outbox_id, outbox_bodies
from support.sessions import (
    approve_course,
    fire_timers,
    pending_timers,
    reach_checkin,
    run_session,
    script_lesson,
    script_questions,
)

pytestmark = pytest.mark.integration

# T0 is 2026-11-18 12:00 UTC; the first check-in lands at 19:00 the next day.
DAY1 = datetime(2026, 11, 19, tzinfo=UTC)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return DAY1 + timedelta(days=day - 1, hours=hour, minutes=minute)


def near(actual: datetime, expected: datetime) -> bool:
    """The driver moves the clock a few seconds per cycle, so a check-in sent
    at 19:00 is stamped a few seconds after it."""
    return abs(actual - expected) < timedelta(minutes=1)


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


async def fire_at(worker, db, clock, settings, when: datetime) -> None:
    clock.set(when)
    await fire_timers(db, clock)
    await drive(worker, db, clock, settings=settings)


async def nudge_rows(db) -> list[dict]:
    rows = await db.fetch("select * from nudges order by id")
    return [dict(row) for row in rows]


async def to_checkin(worker, db, clock, settings, model_client, search_adapter):
    await approve_course(worker, db, clock, settings, model_client, search_adapter)
    await reach_checkin(worker, db, clock, settings)
    assert clock.now() >= at(1, 19)


async def stall_to_pause(worker, db, clock, settings) -> None:
    for when in (at(1, 21, 1), at(2, 19, 1), at(3, 19, 1), at(4, 0, 1)):
        await fire_at(worker, db, clock, settings, when)


# ------------------------------------------------- case 5, NP-AC-1, NP-AC-2


class TestCase5ThreeDaysThenAPause:
    async def test_an_untouched_session_gets_three_nudges_and_a_missed_pause(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        timers = await pending_timers(db, kind="nudge")
        assert len(timers) == 1 and near(timers[0]["due_at"], at(1, 21))

        mark = await last_outbox_id(db)
        await fire_at(worker, db, clock, settings, at(1, 21, 1))
        first = await outbox_bodies(db, after=mark)
        assert len(first) == 1 and "still waiting" in first[0]
        assert (await pending_timers(db, kind="nudge"))[0]["due_at"] == at(2, 19)

        await fire_at(worker, db, clock, settings, at(2, 19, 1))
        await fire_at(worker, db, clock, settings, at(3, 19, 1))
        rows = await nudge_rows(db)
        assert [(r["level"], r["sent_at"] is not None) for r in rows] == [
            (1, True),
            (2, True),
            (3, True),
        ]
        assert {r["policy_id"] for r in rows} == {"escalating-daily-v1"}
        assert "pause at the end of the day" in (await outbox_bodies(db))[-1]
        assert (await pending_timers(db, kind="nudge"))[0]["due_at"] == at(4, 0)

        before = await last_outbox_id(db)
        await fire_at(worker, db, clock, settings, at(4, 0, 1))
        course = await db.fetchrow("select * from courses")
        assert (course["status"], course["paused_reason"]) == ("paused", "missed")
        assert course["spend_paused_seconds"] == 0
        for kind in ("session", "nudge", "replan"):
            assert await pending_timers(db, kind=kind) == []
        notice = await outbox_bodies(db, after=before)
        assert len(notice) == 1 and "/resume" in notice[0]
        assert telemetry.count(Event.COURSE_PAUSED_FOR_MISSED) == 1
        ended = [p for name, p in telemetry.events if name == str(Event.STALL_ENDED)]
        assert [p["outcome"] for p in ended] == ["missed_pause"]
        assert ended[0]["nudges_sent"] == 3
        assert await db.fetchval("select count(*) from outbox where reason = 'nudge'") == 4
        # NP-AC-15. No nudge event carries content.
        for name, properties in telemetry.events:
            if name.startswith(("nudge", "stall", "course_paused_for_missed")):
                assert not set(properties) & FORBIDDEN_PROPERTIES


# ----------------------------------------------- case 6, NP-AC-3, NP-AC-13


class TestCase6ProgressStopsTheCadence:
    async def test_progress_after_nudge_one_means_no_nudge_two(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        await fire_at(worker, db, clock, settings, at(1, 21, 1))
        await run_session(worker, db, clock, settings, model_client, topic=1)
        assert await pending_timers(db, kind="nudge") == []
        ended = [p for name, p in telemetry.events if name == str(Event.STALL_ENDED)]
        assert [p["outcome"] for p in ended] == ["progress"]
        mark = await last_outbox_id(db)
        clock.set(at(2, 19))
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert all("still waiting" not in b for b in await outbox_bodies(db, after=mark))
        assert [r["level"] for r in await nudge_rows(db)] == [1]

    async def test_a_timer_firing_after_progress_exits_without_a_nudge(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """NP-AC-13. A stale timer from before the progress, firing after it,
        is caught by the guard however the two interleave."""
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        course = await db.fetchrow("select id from courses")
        script_lesson(model_client)
        script_questions(model_client, 1)
        clock.set(at(1, 20, 59))
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=settings)
        # A nudge timer for the old anchor, as if it fired in the same instant.
        async with db.transaction() as conn:
            await insert_timer(
                conn,
                kind="nudge",
                due_at=clock.now(),
                payload={
                    "course_id": course["id"],
                    "session_index": 1,
                    "anchor_at": at(1, 19).isoformat(),
                    "purpose": "level",
                    "level": 1,
                },
                now=clock.now(),
            )
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert await nudge_rows(db) == []
        exits = [p for n, p in telemetry.events if n == str(Event.NUDGE_GUARD_EXITED)]
        assert any(p["reason"] == "progress" for p in exits)


class TestCase6SameBatchRace:
    async def test_ready_and_a_due_nudge_in_one_batch_send_no_nudge(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """NP-AC-13 inside one run: the owner must see the session engine's
        in-memory progress, not the committed row."""
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        script_lesson(model_client)
        script_questions(model_client, 1)
        clock.set(at(1, 21, 1))
        await inject(db, clock, "ready")
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert telemetry.count(Event.NUDGE_SENT) == 0
        assert await nudge_rows(db) == []


class TestCase7StallsMidQuizAndNewStalls:
    async def test_a_session_left_mid_quiz_gets_the_same_cadence(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """NP-AC-4, the user's choice: anchored on the last answer, and the
        missed flag set by the Phase 3 rule alone."""
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        script_lesson(model_client)
        script_questions(model_client, 1)
        clock.set(at(1, 19, 30))
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=settings)
        letter = await db.fetchval(
            "select answer_key from quiz_questions where format = 'multiple_choice'"
        )
        await inject(db, clock, letter)
        await drive(worker, db, clock, settings=settings)
        session = await db.fetchrow("select * from learning_sessions")
        assert session["step"] == "question" and session["missed"] is False
        timers = await pending_timers(db, kind="nudge")
        assert len(timers) == 1
        assert near(timers[0]["due_at"], session["last_progress_at"] + timedelta(hours=2))
        await fire_at(worker, db, clock, settings, timers[0]["due_at"] + timedelta(seconds=1))
        sent = [p for n, p in telemetry.events if n == str(Event.NUDGE_SENT)]
        assert sent[0]["anchor_kind"] == "stalled"

    async def test_progress_on_day_two_starts_a_fresh_cadence(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """NP-AC-5. No pause at the end of the original day 3."""
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        await fire_at(worker, db, clock, settings, at(1, 21, 1))
        await fire_at(worker, db, clock, settings, at(2, 19, 1))
        script_lesson(model_client)
        script_questions(model_client, 1)
        clock.set(at(2, 20))
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=settings)
        timers = await pending_timers(db, kind="nudge")
        assert len(timers) == 1 and timers[0]["payload"]["level"] == 1
        await fire_at(worker, db, clock, settings, at(4, 0, 1))
        assert await db.fetchval("select status from courses") == "active"


# --------------------------------------------------- case 5, NP-AC-6, NP-AC-7


class TestCase5NudgeOneDropped:
    async def test_a_nudge_one_with_no_room_before_quiet_hours_is_dropped(
        self,
        db,
        settings,
        clock,
        telemetry,
        worker,
        model_client,
        search_adapter,
        sessions,
        nudger,
    ):
        late = settings.model_copy(
            update={
                "quiet_hours_start": time(22, 0),
                "quiet_hours_end": time(8, 0),
                "nudge_first_delay_hours": 3.5,
            }
        )
        sessions._settings = late
        nudger._settings = late
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        due = (await pending_timers(db, kind="nudge"))[0]["due_at"]
        assert near(due, at(1, 22, 30))
        mark = await last_outbox_id(db)
        await fire_at(worker, db, clock, settings, due + timedelta(seconds=1))
        assert await outbox_bodies(db, after=mark) == []
        rows = await nudge_rows(db)
        assert [(r["level"], r["sent_at"], r["dropped_reason"]) for r in rows] == [
            (1, None, "no_room_before_quiet_hours")
        ]
        # Nudge 2 still follows on day 2, outside quiet hours.
        assert (await pending_timers(db, kind="nudge"))[0]["due_at"] == at(2, 19)
        assert telemetry.count(Event.NUDGE_DROPPED) == 1


# ------------------------------------------------------- case 8, NP-AC-8


class TestCase8TemplateFallback:
    async def test_at_the_ceiling_the_template_goes_alone_with_no_call(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        await db.execute("update courses set run_ceiling_usd = 0")
        await fire_at(worker, db, clock, settings, at(1, 21, 1))
        assert model_client.calls_for(str(TaskSlot.NUDGE_LINE)) == []
        sent = [p for n, p in telemetry.events if n == str(Event.NUDGE_SENT)]
        assert sent[0]["model_line_used"] is False
        assert sent[0]["fallback_reason"] == "spend"
        assert await db.fetchval("select status from courses") == "active"

    async def test_a_failing_model_means_the_template_alone(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        model_client.fail_forever = True
        await fire_at(worker, db, clock, settings, at(1, 21, 1))
        model_client.fail_forever = False
        sent = [p for n, p in telemetry.events if n == str(Event.NUDGE_SENT)]
        assert sent[0]["model_line_used"] is False
        assert sent[0]["fallback_reason"] == "model_error"
        assert (await nudge_rows(db))[0]["sent_at"] is not None


# --------------------------------------------------------- case 9, NP-AC-9


class TestCase9Suppression:
    async def test_pause_leaves_no_nudge_timer_and_resume_starts_a_fresh_cadence(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        await fire_at(worker, db, clock, settings, at(1, 21, 1))
        await inject(db, clock, "/pause")
        await drive(worker, db, clock, settings=settings)
        assert await pending_timers(db, kind="nudge") == []
        clock.set(at(2, 12))
        await inject(db, clock, "/resume")
        await drive(worker, db, clock, settings=settings)
        timers = await pending_timers(db, kind="nudge")
        assert len(timers) == 1
        assert timers[0]["payload"]["level"] == 1
        assert timers[0]["due_at"] > at(2, 12)

    async def test_a_snoozed_checkin_holds_the_nudge_until_after_it(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        clock.set(at(1, 19, 5))
        await inject(db, clock, "/later")
        await drive(worker, db, clock, settings=settings)
        reminder = (await pending_timers(db, purpose="reminder"))[0]["due_at"]
        mark = await last_outbox_id(db)
        await fire_at(worker, db, clock, settings, at(1, 21, 1))
        assert all("still waiting" not in b for b in await outbox_bodies(db, after=mark))
        nudge = (await pending_timers(db, kind="nudge"))[0]
        assert near(nudge["due_at"], reminder + timedelta(hours=2))

    async def test_ending_the_course_leaves_no_nudge_timer(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/endcourse")
        await drive(worker, db, clock, settings=settings)
        await inject(db, clock, "yes")
        await drive(worker, db, clock, settings=settings)
        assert await db.fetchval("select status from courses") == "abandoned"
        assert await pending_timers(db, kind="nudge") == []
        assert await pending_timers(db, kind="replan") == []


# -------------------------------------------------------- case 3, NP-AC-10


class TestCase3PolicyByConfiguration:
    def test_an_unknown_policy_refuses_to_build(
        self, db, gateway, settings, clock, telemetry, sessions, course_files
    ):
        with pytest.raises(UnknownPolicyError):
            Nudger(
                db=db,
                gateway=gateway,
                settings=settings.model_copy(update={"nudge_policy_id": "nope-v1"}),
                clock=clock,
                telemetry=telemetry,
                slots=sessions.slots,
                files=course_files,
            )


# ------------------------------------------------------ case 11, NP-AC-12


class TestCase11ResumeFromMissed:
    async def test_resume_resends_the_waiting_checkin_and_rearms(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await to_checkin(worker, db, clock, settings, model_client, search_adapter)
        await stall_to_pause(worker, db, clock, settings)
        clock.set(at(4, 9))
        await inject(db, clock, "/resume")
        await drive(worker, db, clock, settings=settings)
        assert await db.fetchval("select status from courses") == "active"
        resend = await pending_timers(db, purpose="resend")
        assert len(resend) == 1
        mark = await last_outbox_id(db)
        await fire_at(worker, db, clock, settings, resend[0]["due_at"] + timedelta(seconds=1))
        bodies = await outbox_bodies(db, after=mark)
        assert any("Day 1 of" in b or "Ready when you are" in b for b in bodies)
        timers = await pending_timers(db, kind="nudge")
        assert len(timers) == 1 and timers[0]["payload"]["level"] == 1
        resumed = [p for n, p in telemetry.events if n == str(Event.COURSE_RESUMED)]
        assert resumed[-1]["pause_reason"] == "missed"


# ---------------------------------------------------------- P4-AC-1


class TestUnknownTimerKind:
    async def test_an_unlisted_timer_kind_is_a_routing_error_not_phase_one(
        self, db, settings, clock, worker, caplog
    ):
        async with db.transaction() as conn:
            await insert_timer(
                conn,
                kind="bogus",
                due_at=clock.now(),
                payload={"target": "424242"},
                now=clock.now(),
            )
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert all("Timer fired" not in b for b in await outbox_bodies(db))
        assert "routing error" in caplog.text
