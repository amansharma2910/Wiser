"""Phase 3 edge cases: quiet hours, the slot picker, learner memory and the
quiz engine's failure paths.

Numbering follows the QA sections of the four Phase 3 plans. The real worker
and router, fakes for every vendor, real Postgres.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from wiser.memory.base import MemoryUnavailableError
from wiser.models import MessageReason, OutboundMessage, RunOutcome, TaskSlot
from wiser.sender.service import Sender
from wiser.telemetry.base import Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import CHAT_ID, drive, inject, last_outbox_id, outbox_bodies, said
from support.sessions import (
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

NIGHT = datetime(2026, 11, 19, 2, 0, tzinfo=UTC)


@pytest.fixture
def keyed_settings(settings):
    """Named for its Phase 3 role; since ADR 0023 there is no key to set,
    and a connected calendar is a Composio account reference on the row."""
    return settings


@pytest.fixture
def worker(
    db, keyed_settings, clock, telemetry, alerter, planner, sessions, nudger, replanner, verifier
) -> Worker:
    sessions._settings = keyed_settings
    sessions._slots._settings = keyed_settings
    nudger._settings = keyed_settings
    replanner._settings = keyed_settings
    return Worker(
        db,
        settings=keyed_settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        # Production parity: every owner the runtime builds (Phase 4).
        handler=Handler(
            planner, sessions, nudges=nudger, replans=replanner, verifier=verifier
        ).handle,
    )


async def connect_calendar(db, clock, token="ca_connected_1") -> None:  # noqa: S107  an id
    """A connection Composio holds (ADR 0023): the row keeps only its ids."""
    await db.execute(
        """
        insert into calendar_connections (
            id, provider, connected_account_id, composio_user_id, connected_at
        ) values (1, 'composio', $1, 'wiser-learner', $2)
        """,
        token,
        clock.now(),
    )


# ------------------------------------------------------ SE-AC-16, ADR 0014


class TestQuietHoursExemption:
    def handler_replying(self, inbound_at):
        async def handle(events, **kwargs):
            outcome = RunOutcome()
            outcome.messages.append(
                OutboundMessage(
                    target=str(CHAT_ID),
                    body="feedback",
                    reason=MessageReason.REPLY,
                    in_reply_to_at=inbound_at,
                )
            )
            return outcome

        return handle

    async def run(self, db, quiet_settings, clock, telemetry, alerter, inbound_at):
        worker = Worker(
            db,
            settings=quiet_settings,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=self.handler_replying(inbound_at),
        )
        await inject(db, clock, "an answer")
        clock.advance(seconds=quiet_settings.debounce_seconds + 1)
        await worker.run_once()
        return await db.fetchrow("select * from outbox order by id desc limit 1")

    async def test_a_prompt_reply_is_sent_inside_quiet_hours_and_flagged(
        self, db, quiet_settings, clock, telemetry, alerter, adapter
    ):
        clock.set(NIGHT)
        row = await self.run(db, quiet_settings, clock, telemetry, alerter, NIGHT)
        assert row["quiet_hours_exempt"] is True
        assert row["held_for_quiet_hours"] is False
        sender = Sender(
            db, adapter, settings=quiet_settings, clock=clock, telemetry=telemetry, alerter=alerter
        )
        assert await sender.run_once() is True
        assert telemetry.count(Event.QUIET_HOURS_VIOLATED) == 0
        assert telemetry.count(Event.QUIET_HOURS_EXEMPTED) == 1

    async def test_a_reply_sixteen_minutes_late_is_held(
        self, db, quiet_settings, clock, telemetry, alerter, adapter
    ):
        clock.set(NIGHT)
        row = await self.run(
            db, quiet_settings, clock, telemetry, alerter, NIGHT - timedelta(minutes=16)
        )
        assert row["quiet_hours_exempt"] is False
        assert row["held_for_quiet_hours"] is True
        sender = Sender(
            db, adapter, settings=quiet_settings, clock=clock, telemetry=telemetry, alerter=alerter
        )
        assert await sender.run_once() is False

    async def test_a_message_wiser_starts_is_always_held(
        self, db, quiet_settings, clock, telemetry, alerter
    ):
        """A check-in carries no inbound instant, so it is never exempt."""
        clock.set(NIGHT)
        row = await self.run(db, quiet_settings, clock, telemetry, alerter, None)
        assert row["quiet_hours_exempt"] is False
        assert row["held_for_quiet_hours"] is True


# -------------------------------------------------------------- slot picker


class TestSlotPickerWithACalendar:
    async def test_the_first_free_fit_comes_from_the_calendar(
        self, db, keyed_settings, clock, worker, model_client, search_adapter, calendar_adapter
    ):
        """SP-AC-2 through the engine: busy 18:00 to 19:00 gives 19:00."""
        await connect_calendar(db, clock)
        tomorrow = (clock.now() + timedelta(days=1)).date()
        calendar_adapter.busy_between(
            datetime(tomorrow.year, tomorrow.month, tomorrow.day, 18, tzinfo=UTC),
            datetime(tomorrow.year, tomorrow.month, tomorrow.day, 18, 45, tzinfo=UTC),
        )
        await approve_course(worker, db, clock, keyed_settings, model_client, search_adapter)
        timer = (await pending_timers(db, purpose="checkin"))[0]
        assert (timer["due_at"].hour, timer["due_at"].minute) == (18, 45)
        assert timer["payload"]["slot_source"] == "calendar"

    async def test_a_failing_calendar_falls_back_to_the_fixed_slot(
        self,
        db,
        keyed_settings,
        clock,
        telemetry,
        worker,
        model_client,
        search_adapter,
        calendar_adapter,
    ):
        """SP-AC-4."""
        await connect_calendar(db, clock)
        calendar_adapter.fail_forever = True
        await approve_course(worker, db, clock, keyed_settings, model_client, search_adapter)
        timer = (await pending_timers(db, purpose="checkin"))[0]
        assert (timer["due_at"].hour, timer["payload"]["slot_source"]) == (19, "fixed")
        assert telemetry.count(Event.CALENDAR_CALL_FAILED) >= 1

    async def test_a_revoked_token_asks_once_to_reconnect(
        self,
        db,
        keyed_settings,
        clock,
        worker,
        model_client,
        search_adapter,
        calendar_adapter,
        alert_sender,
    ):
        """SP-AC-5. One message over several picks, and one alert email."""
        await connect_calendar(db, clock, token="revoked")
        calendar_adapter.revoked.append("revoked")
        await approve_course(worker, db, clock, keyed_settings, model_client, search_adapter)
        for topic in (1, 2):
            await reach_checkin(worker, db, clock, keyed_settings)
            await run_session(worker, db, clock, keyed_settings, model_client, topic=topic)
        bodies = await outbox_bodies(db)
        assert sum("cannot read your calendar" in b for b in bodies) == 1
        assert len(alert_sender.alerts) == 1

    async def test_a_slot_that_became_busy_moves_at_fire_time(
        self, db, keyed_settings, clock, worker, model_client, search_adapter, calendar_adapter
    ):
        """SP-AC-15, a Must since 2026-11-21."""
        await connect_calendar(db, clock)
        await approve_course(worker, db, clock, keyed_settings, model_client, search_adapter)
        timer = (await pending_timers(db, purpose="checkin"))[0]
        planned = timer["due_at"]
        calendar_adapter.busy_between(planned, planned + timedelta(minutes=60))
        clock.set(planned)
        mark = await last_outbox_id(db)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=keyed_settings)
        assert not await said(db, "Day 1 of", after=mark)
        moved = (await pending_timers(db, purpose="checkin"))[0]
        assert moved["due_at"] == planned + timedelta(minutes=60)
        await reach_checkin(worker, db, clock, keyed_settings)
        assert await said(db, "Day 1 of", after=mark)


# ------------------------------------------------------------- memory layer


class TestLearnerMemory:
    async def test_a_misconception_is_recorded_synced_and_recalled(
        self,
        db,
        keyed_settings,
        clock,
        telemetry,
        worker,
        model_client,
        search_adapter,
        memory_adapter,
    ):
        """ML-AC-4, ML-AC-5 and M8."""
        await approve_course(worker, db, clock, keyed_settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, keyed_settings)
        script_lesson(model_client)
        script_questions(model_client, 1)
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=keyed_settings)
        await inject(db, clock, await correct_letter(db))
        await drive(worker, db, clock, settings=keyed_settings)
        script_grade(model_client, "partial", misconception="Thinks Postgres takes it for you.")
        await inject(db, clock, "Postgres takes the lock for you.")
        await drive(worker, db, clock, settings=keyed_settings)
        fact = await db.fetchrow("select * from learner_facts where kind = 'misconception'")
        assert fact is not None and fact["source_answer_id"] is not None
        clock.advance(seconds=5)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=keyed_settings)
        fact = await db.fetchrow("select * from learner_facts where kind = 'misconception'")
        assert fact["synced_at"] is not None
        assert all(
            call.get("infer") is False for call in memory_adapter.calls if call["op"] == "add"
        )
        script_grade(model_client, "correct")
        await inject(db, clock, "an applied answer")
        await drive(worker, db, clock, settings=keyed_settings)
        await reach_checkin(worker, db, clock, keyed_settings)
        script_lesson(model_client)
        script_questions(model_client, 2)
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=keyed_settings)
        lesson = str(model_client.calls_for(str(TaskSlot.SESSION_LESSON))[-1]["messages"])
        assert "Thinks Postgres takes it for you." in lesson

    async def test_a_mem0_outage_loses_nothing_and_never_blocks(
        self,
        db,
        keyed_settings,
        clock,
        telemetry,
        worker,
        model_client,
        search_adapter,
        memory_adapter,
    ):
        """ML-AC-6 and ML-AC-7."""
        memory_adapter.fail_forever = True
        memory_adapter.fail_with = MemoryUnavailableError
        await approve_course(worker, db, clock, keyed_settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, keyed_settings)
        await inject(db, clock, "please use more worked examples")
        await drive(worker, db, clock, settings=keyed_settings)
        await run_session(worker, db, clock, keyed_settings, model_client, topic=1)
        assert (await db.fetchrow("select status from learning_sessions"))["status"] == "completed"
        fact = await db.fetchrow("select * from learner_facts where kind = 'preference'")
        assert fact["synced_at"] is None
        recalls = telemetry.properties_for(Event.FACTS_RECALLED)
        assert recalls and all(r["source"] == "postgres" for r in recalls)
        memory_adapter.fail_forever = False
        clock.advance(minutes=5)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=keyed_settings)
        fact = await db.fetchrow("select * from learner_facts where kind = 'preference'")
        assert fact["synced_at"] is not None
        assert len(memory_adapter.memories) == 1

    async def test_forget_removes_a_fact_everywhere(
        self, db, keyed_settings, clock, worker, model_client, search_adapter, memory_adapter
    ):
        """ML-AC-11 and memory-layer S2."""
        await approve_course(worker, db, clock, keyed_settings, model_client, search_adapter)
        await inject(db, clock, "please use more worked examples")
        await drive(worker, db, clock, settings=keyed_settings)
        clock.advance(seconds=5)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=keyed_settings)
        fact = await db.fetchrow("select * from learner_facts")
        assert fact["mem0_id"] in memory_adapter.memories
        await inject(db, clock, "/memory")
        await drive(worker, db, clock, settings=keyed_settings)
        assert await said(db, "worked examples")
        memory_adapter.fail_next = 1
        await inject(db, clock, f"/forget {fact['id']}")
        await drive(worker, db, clock, settings=keyed_settings)
        for _ in range(3):
            clock.advance(minutes=2)
            await fire_timers(db, clock)
            await drive(worker, db, clock, settings=keyed_settings)
        fact = await db.fetchrow("select * from learner_facts")
        assert fact["forgotten_at"] is not None and fact["mem0_deleted_at"] is not None
        assert memory_adapter.memories == {}


class TestPreferencesAcrossCourses:
    async def test_a_preference_carries_into_the_next_course(
        self, db, keyed_settings, clock, worker, model_client, search_adapter
    ):
        """ML-AC-14 and memory-layer S3, reachable inside Phase 3 because
        /endcourse lets a second course follow the first."""
        await approve_course(worker, db, clock, keyed_settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, keyed_settings)
        await inject(db, clock, "please use more worked examples")
        await drive(worker, db, clock, settings=keyed_settings)
        await inject(db, clock, "/endcourse")
        await drive(worker, db, clock, settings=keyed_settings)
        await inject(db, clock, "yes")
        await drive(worker, db, clock, settings=keyed_settings)
        await approve_course(worker, db, clock, keyed_settings, model_client, search_adapter)
        assert await db.fetchval("select count(*) from courses") == 2
        await reach_checkin(worker, db, clock, keyed_settings)
        script_lesson(model_client)
        script_questions(model_client, 1)
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=keyed_settings)
        lesson = str(model_client.calls_for(str(TaskSlot.SESSION_LESSON))[-1]["messages"])
        assert "please use more worked examples" in lesson


# ------------------------------------------------------- quiz-engine edges


class TestQuizEdges:
    async def to_question_one(self, worker, db, clock, settings, model_client, search_adapter):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, settings)
        script_lesson(model_client)
        script_questions(model_client, 1)
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=settings)

    async def test_an_unreadable_choice_is_asked_again_not_graded(
        self, db, keyed_settings, clock, worker, model_client, search_adapter
    ):
        await self.to_question_one(worker, db, clock, keyed_settings, model_client, search_adapter)
        await inject(db, clock, "the second one I think")
        await drive(worker, db, clock, settings=keyed_settings)
        assert await db.fetchval("select count(*) from quiz_answers") == 0
        assert await said(db, "Reply with the letter")
        # Quiz-engine M5: re-asked once, then graded wrong by rule.
        await inject(db, clock, "still not sure, the middle?")
        await drive(worker, db, clock, settings=keyed_settings)
        row = await db.fetchrow("select band, graded_via from quiz_answers")
        assert (row["band"], row["graded_via"]) == ("wrong", "rule")

    async def test_i_dont_know_is_graded_wrong_with_no_model_call(
        self, db, keyed_settings, clock, worker, model_client, search_adapter
    ):
        """QE-AC-13."""
        await self.to_question_one(worker, db, clock, keyed_settings, model_client, search_adapter)
        await inject(db, clock, await correct_letter(db))
        await drive(worker, db, clock, settings=keyed_settings)
        await inject(db, clock, "I don't know")
        await drive(worker, db, clock, settings=keyed_settings)
        assert model_client.calls_for(str(TaskSlot.QUIZ_GRADING)) == []
        row = await db.fetchrow(
            "select a.* from quiz_answers a join quiz_questions q on q.id = a.question_id "
            "where q.position = 2"
        )
        assert (row["band"], row["graded_via"]) == ("wrong", "rule")

    async def test_a_set_breaking_the_rules_is_retried_never_stored(
        self, db, keyed_settings, clock, worker, model_client, search_adapter
    ):
        """QE-AC-1. Two multiple choice questions fail the step."""
        await approve_course(worker, db, clock, keyed_settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, keyed_settings)
        script_lesson(model_client)
        bad = {
            "questions": [
                dict(q)
                for q in __import__("support.sessions", fromlist=["x"]).question_set(1)["questions"]
            ]
        }
        bad["questions"][1] = dict(bad["questions"][0])
        model_client.script(str(TaskSlot.QUIZ_QUESTIONS), bad)
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=keyed_settings)
        assert await db.fetchval("select count(*) from quiz_questions") == 0
        script_questions(model_client, 1)
        clock.advance(minutes=5)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=keyed_settings)
        assert await db.fetchval("select count(*) from quiz_questions") == 3

    async def test_a_grading_failure_delays_feedback_and_keeps_the_answer(
        self, db, keyed_settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """QE-AC-6 and QE-AC-7."""
        await self.to_question_one(worker, db, clock, keyed_settings, model_client, search_adapter)
        await inject(db, clock, await correct_letter(db))
        await drive(worker, db, clock, settings=keyed_settings)
        model_client.fail_forever = True
        await inject(db, clock, "My explanation.")
        await drive(worker, db, clock, settings=keyed_settings)
        model_client.fail_forever = False
        assert await said(db, "I could not grade that just now")
        assert telemetry.count(Event.GRADING_DELAYED) == 1
        script_grade(model_client, "correct")
        clock.advance(minutes=5)
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=keyed_settings)
        row = await db.fetchrow(
            "select a.* from quiz_answers a join quiz_questions q on q.id = a.question_id "
            "where q.position = 2"
        )
        assert row["answer"] == "My explanation." and row["band"] == "correct"

    async def test_reviews_follow_a_topics_last_session_and_the_boxes(
        self, db, keyed_settings, clock, worker, model_client, search_adapter
    ):
        """QE-AC-8 and QE-AC-9 over a seven-day course of three topics."""
        await approve_course(
            worker, db, clock, keyed_settings, model_client, search_adapter, days=6, topics=3
        )
        # Topic 1 runs sessions 1 and 2; it enters review after session 2.
        await reach_checkin(worker, db, clock, keyed_settings)
        await run_session(worker, db, clock, keyed_settings, model_client, topic=1)
        assert await db.fetchval("select count(*) from review_state") == 0
        await reach_checkin(worker, db, clock, keyed_settings)
        await run_session(worker, db, clock, keyed_settings, model_client, topic=1)
        state = await db.fetchrow("select * from review_state where topic_position = 1")
        assert state["box"] == 1
        # Session 3 carries one review of topic 1, answered wrong: box 1 again.
        await reach_checkin(worker, db, clock, keyed_settings)
        await run_session(
            worker,
            db,
            clock,
            keyed_settings,
            model_client,
            topic=2,
            reviews=[1],
            review_bands=("wrong",),
        )
        state = await db.fetchrow("select * from review_state where topic_position = 1")
        assert (state["box"], state["last_band"]) == (1, "wrong")
        reviews = await db.fetchval("select count(*) from quiz_questions where is_review")
        assert reviews == 1
        # Session 4 reviews topic 1 again in a different format (quiz-engine
        # M9), answered correct after the miss: an explanation that worked
        # (memory-layer M6).
        clock.advance(days=1)
        await reach_checkin(worker, db, clock, keyed_settings)
        await run_session(
            worker,
            db,
            clock,
            keyed_settings,
            model_client,
            topic=2,
            reviews=[1],
            review_bands=("correct",),
        )
        prompt = str(model_client.calls_for(str(TaskSlot.QUIZ_QUESTIONS))[-1]["messages"])
        assert "(format: applied)" in prompt
        worked = await db.fetchrow("select * from learner_facts where kind = 'worked_explanation'")
        assert worked is not None and worked["topic_position"] == 1

    async def test_a_dispute_is_recorded_next_to_the_grade(
        self, db, keyed_settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """QE-AC-14."""
        await self.to_question_one(worker, db, clock, keyed_settings, model_client, search_adapter)
        await inject(db, clock, await correct_letter(db))
        await drive(worker, db, clock, settings=keyed_settings)
        await inject(db, clock, "/dispute")
        await drive(worker, db, clock, settings=keyed_settings)
        assert (
            await db.fetchval("select count(*) from quiz_answers where disputed_at is not null")
            == 1
        )
        assert telemetry.count(Event.GRADE_DISPUTED) == 1
        assert model_client.calls_for(str(TaskSlot.QUIZ_GRADING)) == []
