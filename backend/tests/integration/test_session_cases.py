"""Session engine and quiz engine, integration test cases.

Numbering follows QA section 12.3 of
docs/plans/implementation_plan_session-engine_2.md, with the quiz-engine,
memory-layer and slot-picker cases that run through the same machine. The
real worker and router, fakes for the channel, gateway, search, calendar and
memory, real Postgres and a temporary course directory.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from wiser.channels.fake import SimulatedProcessDeath
from wiser.models import TaskSlot
from wiser.repository import insert_timer
from wiser.telemetry.base import FORBIDDEN_PROPERTIES, Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import CHAT_ID, drive, inject, last_outbox_id, outbox_bodies, said
from support.sessions import (
    TOPIC_EXTRACT,
    approve_course,
    correct_letter,
    fire_timers,
    pending_timers,
    reach_checkin,
    run_session,
    script_grade,
    script_lesson,
    script_questions,
)

pytestmark = pytest.mark.integration


def read_file(path) -> str:
    """A blocking read in an async test, kept behind a helper as in the
    planner suite: the course file is kilobytes, read once."""
    return Path(path).read_text()


@pytest.fixture
def worker(
    db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner, verifier
) -> Worker:
    return Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        # Production parity: every owner the runtime builds (Phase 4).
        handler=Handler(
            planner, sessions, nudges=nudger, replans=replanner, verifier=verifier
        ).handle,
    )


class TestCase8ACompressedCourse:
    async def test_three_study_days_run_end_to_end(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """SE-AC-4 and SE-AC-18. Three check-ins, three lessons, nine
        questions with feedback, one closing message."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        assert len(await pending_timers(db, purpose="checkin")) == 1
        for topic in (1, 2, 3):
            await reach_checkin(worker, db, clock, settings)
            await run_session(worker, db, clock, settings, model_client, topic=topic)

        sessions = await db.fetch("select * from learning_sessions order by session_index")
        assert [s["status"] for s in sessions] == ["completed"] * 3
        assert await db.fetchval("select count(*) from quiz_answers where band is not null") == 9
        course = await db.fetchrow("select * from courses")
        assert course["status"] == "completed"
        assert telemetry.count(Event.COURSE_COMPLETED) == 1
        bodies = await outbox_bodies(db)
        assert sum("That is the end of" in b for b in bodies) == 1
        # Quiz-engine M7 and M4, memory-layer M2.
        assert (
            await db.fetchval(
                "select count(*) from quiz_answers where study_day is null or study_week is null"
            )
            == 0
        )
        assert (
            await db.fetchval(
                "select count(*) from quiz_questions where topic_position = 1 "
                "and source_item_id is not null"
            )
            == 3
        )
        content = read_file(course["markdown_path"])
        reported = content.split("## Reported to the learner")[1]
        assert reported.count("Session ") == 3
        assert "Course closed: 3 of 3" in reported
        assert len(model_client.calls_for(str(TaskSlot.QUIZ_GRADING))) == 6
        # SE-AC-20: every event is in the taxonomy, and no property carries
        # content, whatever the call site passed.
        names = {str(event) for event in Event}
        for name, properties in telemetry.events:
            assert name in names
            assert not set(properties) & FORBIDDEN_PROPERTIES
            assert "advisory" not in str(properties).lower()


# ---------------------------------------------------------------- helpers


async def start_first_session(worker, db, clock, settings, model_client, search_adapter, **kw):
    await approve_course(worker, db, clock, settings, model_client, search_adapter, **kw)
    await reach_checkin(worker, db, clock, settings)


async def open_session(db):
    return await db.fetchrow("select * from learning_sessions where status = 'open'")


async def to_question_one(worker, db, clock, settings, model_client, topic=1, reviews=None):
    script_lesson(model_client)
    script_questions(model_client, topic, reviews=reviews)
    await inject(db, clock, "ready")
    await drive(worker, db, clock, settings=settings)


async def to_free_text_question(worker, db, clock, settings, model_client):
    await to_question_one(worker, db, clock, settings, model_client)
    await inject(db, clock, await correct_letter(db))
    await drive(worker, db, clock, settings=settings)


# ------------------------------------------------------------- case 1, 4


class TestCase4FirstCheckin:
    async def test_approval_schedules_one_checkin_on_the_next_local_day(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """SE-AC-1. One session timer, the next local day, at the fixed slot."""
        clock.set(datetime(2026, 11, 18, 23, 20, tzinfo=UTC))
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        timers = await pending_timers(db, purpose="checkin")
        assert len(timers) == 1
        due = timers[0]["due_at"]
        approved = (await db.fetchrow("select approved_at from courses"))["approved_at"]
        assert due.date() == approved.date() + timedelta(days=1)
        assert (due.hour, due.minute) == (19, 0)
        assert due > clock.now()


class TestCourseDatesAnchorAtApproval:
    """Fix course-dates-anchored-at-planning-start."""

    async def test_a_draft_approved_two_days_late_starts_after_approval(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        planned_on = clock.now().date()
        await approve_course(
            worker,
            db,
            clock,
            settings,
            model_client,
            search_adapter,
            before_approval=lambda: clock.advance(days=2),
        )
        course = await db.fetchrow("select * from courses")
        assert course["start_date"] == planned_on + timedelta(days=3)
        assert course["estimated_end_date"] == course["start_date"] + timedelta(days=2)
        timer = (await pending_timers(db, purpose="checkin"))[0]
        assert timer["due_at"].date() == course["start_date"]
        await reach_checkin(worker, db, clock, settings)
        first = await open_session(db)
        assert first["planned_date"] == first["first_delivered_at"].date()

    async def test_after_local_midnight_the_start_is_local_tomorrow(
        self,
        db,
        settings,
        clock,
        telemetry,
        alerter,
        planner,
        sessions,
        model_client,
        search_adapter,
    ):
        """00:30 in Asia/Kolkata is 19:00 UTC the day before."""
        local = settings.model_copy(update={"timezone": "Asia/Kolkata"})
        planner._settings = local
        sessions._settings = local
        sessions._slots._settings = local
        kolkata_worker = Worker(
            db,
            settings=local,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner, sessions).handle,
        )
        clock.set(datetime(2026, 11, 18, 19, 0, tzinfo=UTC))
        await approve_course(kolkata_worker, db, clock, local, model_client, search_adapter)
        course = await db.fetchrow("select * from courses")
        assert course["start_date"].isoformat() == "2026-11-20"
        timer = (await pending_timers(db, purpose="checkin"))[0]
        assert timer["due_at"].astimezone(local.tz).date() == course["start_date"]
        assert await said(db, "Dates count from approval")


# ------------------------------------------------------------------ case 9


class TestCase9Readiness:
    async def test_nothing_follows_a_checkin_until_ready(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """SE-AC-2."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        mark = await last_outbox_id(db)
        await inject(db, clock, "hmm")
        await drive(worker, db, clock, settings=settings)
        session = await open_session(db)
        assert session["step"] == "checkin"
        assert model_client.calls_for(str(TaskSlot.SESSION_LESSON)) == []
        assert await said(db, "Reply ready", after=mark)


# ----------------------------------------------------------------- case 10


class TestCase10Grounding:
    async def test_a_topic_without_reading_is_labelled_and_nothing_is_refetched(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """SE-AC-3."""
        await start_first_session(
            worker, db, clock, settings, model_client, search_adapter, reading=False
        )
        searches = search_adapter.search_calls
        await to_question_one(worker, db, clock, settings, model_client)
        assert await said(db, "not drawn from a verified source")
        assert search_adapter.search_calls == searches

    async def test_a_lesson_with_reading_carries_the_extract_and_link(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await to_question_one(worker, db, clock, settings, model_client)
        prompt = str(model_client.calls_for(str(TaskSlot.SESSION_LESSON))[-1]["messages"])
        assert TOPIC_EXTRACT[:60] in prompt
        assert await said(db, "https://a.example.com/locks")
        questions = str(model_client.calls_for(str(TaskSlot.QUIZ_QUESTIONS))[-1]["messages"])
        assert TOPIC_EXTRACT[:60] in questions


# ----------------------------------------------------------------- case 11


class TestCase11CrashRecovery:
    async def test_a_crash_during_grading_resumes_exactly_once(
        self,
        db,
        settings,
        clock,
        telemetry,
        alerter,
        planner,
        sessions,
        model_client,
        search_adapter,
        worker,
        monkeypatch,
    ):
        """SE-AC-5. One grade and one feedback after a crash mid-step."""
        import wiser.faults

        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await to_free_text_question(worker, db, clock, settings, model_client)
        armed = settings.model_copy(update={"fault_injection": "crash_mid_step"})
        crashing = Worker(
            db,
            settings=armed,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner, sessions).handle,
        )

        def die(code: int) -> None:
            raise SimulatedProcessDeath("killed between the call and the commit")

        monkeypatch.setattr(wiser.faults.os, "_exit", die)
        sessions._gateway._settings = armed
        script_grade(model_client, "correct")
        await inject(db, clock, "My explanation.")
        clock.advance(seconds=settings.debounce_seconds + 1)
        await crashing.run_once()  # stores the answer, queues grading
        clock.advance(seconds=settings.debounce_seconds + 1)
        with pytest.raises(SimulatedProcessDeath):
            await crashing.run_once()
        monkeypatch.undo()
        sessions._gateway._settings = settings
        script_grade(model_client, "correct")
        clock.advance(seconds=settings.claim_lease_seconds + 1)
        await drive(worker, db, clock, settings=settings)

        assert await db.fetchval("select count(*) from quiz_answers where band is not null") == 2
        bodies = await outbox_bodies(db)
        assert sum("Graded correct" in b for b in bodies) == 1
        assert sum(b.startswith("Question 3 of 3") for b in bodies) == 1


# ----------------------------------------------------------------- case 12


class TestCase12HoldsAndSlides:
    async def test_an_open_session_holds_the_next_checkin_and_the_schedule_slides(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """SE-AC-6 and session-engine v2 M19 (SE-AC-27)."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        # A second check-in timer falling due while session 1 is open.
        course = await db.fetchrow("select * from courses")
        async with db.transaction() as conn:
            await insert_timer(
                conn,
                kind="session",
                due_at=clock.now(),
                payload={
                    "course_id": course["id"],
                    "purpose": "checkin",
                    "session_index": 2,
                    "planned_at": clock.now().isoformat(),
                },
                now=clock.now(),
            )
        mark = await last_outbox_id(db)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert not await said(db, "Day 2 of", after=mark)
        assert telemetry.count(Event.CHECKIN_HELD) == 1

        clock.advance(days=1)
        await run_session(worker, db, clock, settings, model_client, topic=1)
        first = await db.fetchrow("select * from learning_sessions where session_index = 1")
        assert first["missed"] is True
        assert first["status"] == "completed"
        timer = (await pending_timers(db, purpose="checkin"))[0]
        assert timer["due_at"].date() > first["planned_date"] + timedelta(days=1)
        refreshed = await db.fetchrow("select * from courses")
        assert refreshed["estimated_end_date"] == course["estimated_end_date"]


# ----------------------------------------------------------------- case 13


class TestCase13Controls:
    async def test_pause_stops_checkins_and_resume_schedules_the_next(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """SE-AC-7."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/pause")
        await drive(worker, db, clock, settings=settings)
        assert await pending_timers(db, purpose="checkin") == []
        clock.advance(days=2)
        mark = await last_outbox_id(db)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert not await said(db, "Day 1 of", after=mark)
        await inject(db, clock, "/resume")
        await drive(worker, db, clock, settings=settings)
        assert len(await pending_timers(db, purpose="checkin")) == 1
        resumed = telemetry.properties_for(Event.COURSE_RESUMED)[-1]
        assert resumed["pause_reason"] == "learner"
        assert resumed["paused_s"] >= 2 * 86400

    async def test_later_moves_the_checkin_without_marking_anything(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """SE-AC-8. 19:00 has passed by the time of the snooze, so the next
        study day."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/later")
        await drive(worker, db, clock, settings=settings)
        reminders = await pending_timers(db, purpose="reminder")
        assert len(reminders) == 1
        session = await open_session(db)
        assert session["status"] == "open" and session["step"] == "checkin"
        clock.set(reminders[0]["due_at"])
        mark = await last_outbox_id(db)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert await said(db, "Day 1 of", after=mark)

    async def test_skip_closes_the_session_and_counts_it_not_completed(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """SE-AC-9."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/skip")
        await drive(worker, db, clock, settings=settings)
        first = await db.fetchrow("select * from learning_sessions where session_index = 1")
        assert first["status"] == "skipped"
        assert model_client.calls_for(str(TaskSlot.QUIZ_QUESTIONS)) == []
        assert len(await pending_timers(db, purpose="checkin")) == 1
        assert telemetry.properties_for(Event.SESSION_SKIPPED)[0]["at_step"] == "checkin"


# ------------------------------------------------------------- case 2, 19


class TestCase19Routing:
    async def test_commands_are_deterministic_and_never_graded(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """SE-AC-11."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await to_question_one(worker, db, clock, settings, model_client)
        calls = model_client.call_count
        mark = await last_outbox_id(db)
        await inject(db, clock, "/status")
        await drive(worker, db, clock, settings=settings)
        assert model_client.call_count == calls
        assert await db.fetchval("select count(*) from quiz_answers") == 0
        assert await said(db, "Projected end", after=mark)
        await inject(db, clock, "/timer 5")
        await drive(worker, db, clock, settings=settings)
        assert await said(db, "Timer set for 5 seconds", after=mark)
        await inject(db, clock, "/stop")
        await drive(worker, db, clock, settings=settings)
        assert await said(db, "/endcourse", after=mark)
        assert (await db.fetchrow("select status from courses"))["status"] == "active"

    async def test_a_session_timer_reaches_the_engine_and_a_phase_one_timer_phase_one(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """SE-AC-10."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        async with db.transaction() as conn:
            await insert_timer(
                conn,
                kind="checkin",
                due_at=clock.now(),
                payload={"target": str(CHAT_ID)},
                now=clock.now(),
            )
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert await said(db, "Timer fired: checkin")

    async def test_no_reply_clears_or_rewinds_state(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """SE-AC-12. At the check-in step every phrase leaves it there."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        before = await open_session(db)
        for phrase in (
            "no, actually",
            "scratch that",
            "start over",
            "actually, let me restart",
            "instead, something else",
            "change that",
            " ",
        ):
            await inject(db, clock, phrase)
            await drive(worker, db, clock, settings=settings)
        after = await open_session(db)
        assert after["id"] == before["id"]
        assert after["step"] == "checkin"
        course = await db.fetchrow("select * from courses")
        assert course["status"] == "active"
        assert await db.fetchval("select count(*) from topics") == 3


# ----------------------------------------------------------------- case 6


class TestCase6BatchedAnswers:
    async def test_two_texts_in_one_batch_are_one_answer(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """SE-AC-13 and SE-AC-14."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await to_free_text_question(worker, db, clock, settings, model_client)
        calls = model_client.call_count
        await inject(db, clock, "First half of my answer.")
        await inject(db, clock, "Second half.", update_id=999_001)
        clock.advance(seconds=settings.debounce_seconds + 1)
        await worker.run_once()
        # SE-AC-14: the run that handled the answer made no model call.
        assert model_client.call_count == calls
        script_grade(model_client, "partial")
        await drive(worker, db, clock, settings=settings)
        answer = await db.fetchrow(
            "select * from quiz_answers a join quiz_questions q on q.id = a.question_id "
            "where q.format = 'explain_back'"
        )
        assert answer["answer"] == "First half of my answer.\nSecond half."
        assert answer["messages_joined"] == 2
        assert len(model_client.calls_for(str(TaskSlot.QUIZ_GRADING))) == 1


# ----------------------------------------------------------------- case 16


class TestCase16RunBudget:
    async def test_a_breach_pauses_with_reason_spend_and_resume_raises_it(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """SE-AC-15. Phase 3 calls spend on the run scope, never planning's."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await db.execute("update courses set run_ceiling_usd = 0")
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=settings)
        course = await db.fetchrow("select * from courses")
        assert course["status"] == "paused"
        assert course["paused_reason"] == "spend"
        assert telemetry.properties_for(Event.COURSE_PAUSED_FOR_BUDGET)[-1]["budget"] == "run"
        script_lesson(model_client)
        script_questions(model_client, 1)
        await inject(db, clock, "/resume")
        await drive(worker, db, clock, settings=settings)
        course = await db.fetchrow("select * from courses")
        assert course["status"] == "active"
        assert course["run_ceiling_usd"] > 0
        scopes = {
            row["budget_scope"]
            for row in await db.fetch(
                "select budget_scope from model_calls where task_slot like 'session%' "
                "or task_slot like 'quiz%'"
            )
        }
        assert scopes == {course["run_scope"]}
        assert (await open_session(db))["step"] == "question"


# ----------------------------------------------------------------- case 18


class TestCase18FreeformQuestions:
    async def test_a_question_is_answered_and_changes_nothing(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """SE-AC-17."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        before = await open_session(db)
        model_client.script(
            str(TaskSlot.FREEFORM_ANSWER), {"answer": "Because of the reading.", "grounded": True}
        )
        await inject(db, clock, "why do advisory locks exist?")
        await drive(worker, db, clock, settings=settings)
        after = await open_session(db)
        assert (after["step"], after["status"]) == (before["step"], before["status"])
        assert await said(db, "Because of the reading.")
        assert telemetry.properties_for(Event.FREEFORM_QUESTION_ANSWERED)[0]["grounded"] is True


# ------------------------------------------------------- v2 cases 24 to 27


class TestEndingACourse:
    async def test_endcourse_then_yes_ends_it_in_one_commit(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """SE-AC-26."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/endcourse")
        await drive(worker, db, clock, settings=settings)
        await inject(db, clock, "yes")
        await drive(worker, db, clock, settings=settings)
        course = await db.fetchrow("select * from courses")
        assert course["status"] == "abandoned"
        first = await db.fetchrow("select * from learning_sessions where session_index = 1")
        assert first["status"] == "abandoned"
        assert await pending_timers(db) == [] or all(
            t["payload"].get("purpose") == "memory_sync" for t in await pending_timers(db)
        )
        assert telemetry.count(Event.COURSE_ABANDONED) == 1
        assert sum("is ended" in b for b in await outbox_bodies(db)) == 1

    async def test_any_other_reply_or_a_late_yes_changes_nothing(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/endcourse")
        await drive(worker, db, clock, settings=settings)
        await inject(db, clock, "hmm, no")
        await drive(worker, db, clock, settings=settings)
        assert (await db.fetchrow("select status from courses"))["status"] == "active"
        await inject(db, clock, "/endcourse")
        await drive(worker, db, clock, settings=settings)
        clock.advance(minutes=11)
        await inject(db, clock, "yes")
        await drive(worker, db, clock, settings=settings)
        course = await db.fetchrow("select * from courses")
        assert course["status"] == "active"
        # The late "yes" was routed normally: at the check-in step it is ready.
        assert (await open_session(db))["step"] in {"lesson", "questions", "question"}

    async def test_yes_with_a_question_open_confirms_and_is_not_graded(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await to_free_text_question(worker, db, clock, settings, model_client)
        await inject(db, clock, "/endcourse")
        await drive(worker, db, clock, settings=settings)
        await inject(db, clock, "yes")
        await drive(worker, db, clock, settings=settings)
        assert (await db.fetchrow("select status from courses"))["status"] == "abandoned"
        assert await db.fetchval("select count(*) from quiz_answers") == 1

    async def test_grading_in_flight_exits_without_effect_after_an_ending(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        await to_free_text_question(worker, db, clock, settings, model_client)
        # The first grading attempt fails, so grading is waiting on a retry
        # timer when the course ends.
        model_client.fail_forever = True
        await inject(db, clock, "My answer.")
        await drive(worker, db, clock, settings=settings)
        model_client.fail_forever = False
        assert await said(db, "I could not grade that just now")
        await inject(db, clock, "/endcourse")
        await drive(worker, db, clock, settings=settings)
        await inject(db, clock, "yes")
        await drive(worker, db, clock, settings=settings)
        script_grade(model_client, "correct")
        clock.advance(minutes=30)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert (await db.fetchrow("select status from courses"))["status"] == "abandoned"
        assert await db.fetchval("select count(*) from quiz_answers where band is not null") == 1
        assert not await said(db, "Graded correct")


class TestTheMissedFlag:
    async def test_started_the_same_day_is_not_missed(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """SE-AC-27."""
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        assert (await open_session(db))["missed"] is None
        await to_question_one(worker, db, clock, settings, model_client)
        assert (await open_session(db))["missed"] is False

    async def test_skipped_the_next_day_without_starting_is_missed(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await start_first_session(worker, db, clock, settings, model_client, search_adapter)
        clock.advance(days=1)
        await inject(db, clock, "/skip")
        await drive(worker, db, clock, settings=settings)
        first = await db.fetchrow("select * from learning_sessions where session_index = 1")
        assert first["missed"] is True
