"""Voice answers integration cases.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_voice-answers_1.md.
A course is approved through the real planner, the session engine runs it,
and voice notes enter the inbox as the transport would put them there. The
speech adapter and the channel's download are fakes, scripted per test.
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

from wiser.channels.base import VoiceUnavailable
from wiser.models import EventKind, NormalisedUpdate, TaskSlot
from wiser.repository import insert_telegram_event
from wiser.session import copy as say
from wiser.speech import stage as voice_copy
from wiser.speech.base import SpeechAuthError, SpeechTransientError
from wiser.speech.fake import FakeSpeechToText
from wiser.speech.stage import VoiceStage
from wiser.telemetry.base import FORBIDDEN_PROPERTIES, Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import (
    CHAT_ID,
    draft_payload,
    drive,
    estimate_payload,
    inject,
    last_outbox_id,
    outbox_bodies,
    script_minutes,
)
from support.sessions import (
    approve_course,
    correct_letter,
    reach_checkin,
    script_grade,
    script_lesson,
    script_questions,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def speech() -> FakeSpeechToText:
    return FakeSpeechToText()


@pytest.fixture
def voice(settings, db, adapter, speech, gateway, telemetry, clock, alerter) -> VoiceStage:
    return VoiceStage(
        settings=settings,
        db=db,
        channel=adapter,
        speech=speech,
        gateway=gateway,
        telemetry=telemetry,
        clock=clock,
        alerter=alerter,
    )


def make_worker(db, settings, clock, telemetry, alerter, planner, sessions, owners, voice):
    nudger, replanner, verifier = owners
    return Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=Handler(
            planner, sessions, nudges=nudger, replans=replanner, verifier=verifier, voice=voice
        ).handle,
    )


@pytest.fixture
def worker(
    db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner, verifier, voice
):
    return make_worker(
        db, settings, clock, telemetry, alerter, planner, sessions,
        (nudger, replanner, verifier), voice,
    )  # fmt: skip


async def inject_voice(db, clock, *, file_id: str = "voice-1", duration: int | None = 8) -> int:
    update_id = int(clock.now().timestamp() * 1000) % 2_000_000_000
    async with db.transaction() as conn:
        return await insert_telegram_event(
            conn,
            NormalisedUpdate(
                update_id=update_id,
                chat_id=CHAT_ID,
                sender_id=CHAT_ID,
                kind=EventKind.VOICE,
                voice_file_id=file_id,
                raw={"update_id": update_id, "message": {"voice": {"file_id": file_id}}},
                voice_duration_secs=duration,
            ),
            correlation_id=f"test-voice-{update_id}",
            now=clock.now(),
        )


async def speak(worker, db, clock, settings, **kwargs) -> list[str]:
    after = await last_outbox_id(db)
    await inject_voice(db, clock, **kwargs)
    await drive(worker, db, clock, settings=settings)
    return await outbox_bodies(db, after=after)


async def open_question(worker, db, clock, settings, model_client, search_adapter) -> dict:
    course = await approve_course(worker, db, clock, settings, model_client, search_adapter)
    await reach_checkin(worker, db, clock, settings)
    script_lesson(model_client)
    script_questions(model_client, 1)
    await inject(db, clock, "ready")
    await drive(worker, db, clock, settings=settings)
    return course


async def answers(db) -> int:
    return await db.fetchval("select count(*) from quiz_answers")


async def transcribe_rows(db) -> list[dict]:
    rows = await db.fetch(
        "select budget_scope, model, cost_usd, cost_source from model_calls "
        "where task_slot = $1 order by id",
        str(TaskSlot.TRANSCRIBE),
    )
    return [dict(r) for r in rows]


class TestCase5And6SpokenAnswers:
    """VA-AC-1 and VA-AC-2."""

    async def test_a_spoken_letter_then_a_spoken_free_text_answer(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        letter = await correct_letter(db)

        speech.say(f"option {letter.upper()}.")
        bodies = await speak(worker, db, clock, settings)
        assert bodies[0] == f'Heard: "option {letter.upper()}."'
        assert await answers(db) == 1
        band = await db.fetchval("select band from quiz_answers order by id desc limit 1")
        assert band == "correct"

        speech.say("An advisory lock is held per session and released at the end.")
        script_grade(model_client, "correct")
        bodies = await speak(worker, db, clock, settings, file_id="voice-2")
        assert bodies[0].startswith('Heard: "An advisory lock')
        assert any("Graded correct" in body for body in bodies)

        row = await db.fetchrow(
            "select transcript, transcript_confidence, transcript_vendor, voice_duration_secs "
            "from events where kind = 'voice' order by id desc limit 1"
        )
        assert row["transcript"].startswith("An advisory lock")
        assert row["transcript_confidence"] == pytest.approx(0.95)
        assert row["transcript_vendor"] == "fake"
        assert row["voice_duration_secs"] == 8

    async def test_an_ambiguous_spoken_choice_is_asked_again_without_a_grade(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        speech.say("B or C")
        bodies = await speak(worker, db, clock, settings)
        assert bodies == ['Heard: "B or C"', say.SPOKEN_CHOICE_UNCLEAR]
        assert await answers(db) == 0
        # The typed re-ask is still unused: a wrong typed letter is re-asked.
        letter = await correct_letter(db)
        await inject(db, clock, letter)
        await drive(worker, db, clock, settings=settings)
        assert await answers(db) == 1


class TestCase7UntrustedTranscripts:
    """VA-AC-3."""

    @pytest.mark.parametrize(("text", "confidence"), [("mmm the lock", 0.2), ("", 0.9)])
    async def test_nothing_is_graded_or_echoed(
        self, worker, db, clock, settings, model_client, search_adapter, speech, text, confidence
    ):
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        speech.say(text, confidence=confidence)
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.UNCLEAR]
        assert await answers(db) == 0


class TestCase8Confirmations:
    """VA-AC-4."""

    async def test_a_spoken_yes_never_approves_a_syllabus(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=3, topics=3))
        model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload(topics=3))
        search_adapter.set_default_results([])
        script_minutes(model_client, 30)
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ("beginner", "ship a feature", "30"):
            await drive(worker, db, clock, settings=settings, limit=4)
            await inject(db, clock, answer)
        await drive(worker, db, clock, settings=settings)

        speech.say("yes approve it")
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.TYPE_IT]
        assert speech.calls == []
        assert await db.fetchval("select count(*) from courses") == 0

        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)
        assert await db.fetchval("select count(*) from courses") == 1

    async def test_a_spoken_yes_neither_ends_nor_cancels_an_end_request(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/endcourse")
        await drive(worker, db, clock, settings=settings)
        speech.say("yes")
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.TYPE_IT]
        row = await db.fetchrow("select status, end_requested_at from courses")
        assert row["status"] == "active"
        assert row["end_requested_at"] is not None


class TestCase10To12Refusals:
    """VA-AC-7 to VA-AC-10."""

    async def test_voice_cannot_start_a_course(self, worker, db, clock, settings, speech, adapter):
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.NO_COURSE]
        assert speech.calls == [] and adapter.voice_downloads == []
        assert await transcribe_rows(db) == []

    async def test_an_expired_file_is_asked_for_again(
        self, worker, db, clock, settings, model_client, search_adapter, speech, adapter
    ):
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        adapter.voice_errors.append(VoiceUnavailable("gone"))
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.SEND_AGAIN]
        assert speech.calls == []
        status = await db.fetchval("select status from events order by id desc limit 1")
        assert status == "done"

    async def test_a_long_note_is_refused_before_any_cost(
        self, worker, db, clock, settings, model_client, search_adapter, speech, adapter
    ):
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        bodies = await speak(worker, db, clock, settings, duration=600)
        assert bodies == [voice_copy.TOO_LONG]
        assert adapter.voice_downloads == [] and speech.calls == []

    async def test_one_transient_failure_is_retried(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        letter = await correct_letter(db)
        speech.fail_with(SpeechTransientError("busy"))
        speech.say(letter)
        bodies = await speak(worker, db, clock, settings)
        assert bodies[0] == f'Heard: "{letter}"'
        assert len(speech.calls) == 2

    async def test_two_transient_failures_ask_the_learner_to_type(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        speech.fail_with(SpeechTransientError("busy"))
        speech.fail_with(SpeechTransientError("busy"))
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.FAILED]
        assert await answers(db) == 0


class TestCase13Spend:
    """VA-AC-11, VA-AC-12 and VA-AC-20 (a spoken intake answer)."""

    async def test_intake_spends_on_the_planning_scope_and_a_course_on_its_run_scope(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=3, topics=3))
        model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload(topics=3))
        search_adapter.set_default_results([])
        script_minutes(model_client, 45)
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ("beginner", "ship a feature"):
            await drive(worker, db, clock, settings=settings, limit=4)
            await inject(db, clock, answer)
        await drive(worker, db, clock, settings=settings, limit=4)
        speech.say("about forty five minutes", duration_secs=36.0)
        await speak(worker, db, clock, settings)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)

        course = await db.fetchrow("select * from courses")
        assert course["minutes_per_day"] == 45
        rows = await transcribe_rows(db)
        assert len(rows) == 1
        assert rows[0]["model"] == settings.voice_model
        assert rows[0]["cost_source"] == "table"
        assert rows[0]["cost_usd"] == Decimal("0.002000")
        planner_scope = await db.fetchval("select budget_scope from planner_sessions limit 1")
        assert rows[0]["budget_scope"] == planner_scope

        await reach_checkin(worker, db, clock, settings)
        script_lesson(model_client)
        script_questions(model_client, 1)
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=settings)
        speech.say(await correct_letter(db))
        await speak(worker, db, clock, settings, file_id="voice-2")
        rows = await transcribe_rows(db)
        run_scope = await db.fetchval("select run_scope from courses")
        assert rows[-1]["budget_scope"] == (run_scope or f"run-course-{course['id']}")

    async def test_the_ceiling_stops_voice_and_never_pauses_the_course(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        await db.execute("update courses set run_ceiling_usd = 0")
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.TYPE_IT]
        assert speech.calls == []
        assert await db.fetchval("select paused_reason from courses") is None


class TestCase14KeysAndAlerts:
    """VA-AC-13 and VA-AC-14."""

    async def test_no_key_means_a_type_it_reply(
        self, db, clock, settings, telemetry, alerter, planner, sessions, nudger, replanner,
        verifier, adapter, gateway, model_client, search_adapter,
    ):  # fmt: skip
        stage = VoiceStage(
            settings=settings, db=db, channel=adapter, speech=None, gateway=gateway,
            telemetry=telemetry, clock=clock, alerter=alerter,
        )  # fmt: skip
        worker = make_worker(
            db, settings, clock, telemetry, alerter, planner, sessions,
            (nudger, replanner, verifier), stage,
        )  # fmt: skip
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.DISABLED]
        assert adapter.voice_downloads == []

    async def test_a_rejected_key_alerts_once_and_stops_calling(
        self, worker, db, clock, settings, model_client, search_adapter, speech, alert_sender
    ):
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        speech.fail_with(SpeechAuthError("bad key"))
        assert await speak(worker, db, clock, settings) == [voice_copy.FAILED]
        for index in range(2):
            bodies = await speak(worker, db, clock, settings, file_id=f"voice-{index + 2}")
            assert bodies == [voice_copy.DISABLED]
        assert len(speech.calls) == 1
        speech_alerts = [a for a in alert_sender.alerts if str(a.alert_type) == "speech_auth"]
        assert len(speech_alerts) == 1


class TestCase21ContentFree:
    """VA-AC-15: voice telemetry carries duration and confidence only."""

    async def test_no_voice_event_carries_content(
        self, worker, db, clock, settings, model_client, search_adapter, speech, telemetry
    ):
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        speech.say("mumble", confidence=0.1)
        await speak(worker, db, clock, settings)
        speech.say(await correct_letter(db))
        await speak(worker, db, clock, settings, file_id="voice-2")
        names = {name for name, _ in telemetry.events}
        assert {str(Event.VOICE_RECEIVED), str(Event.VOICE_TRANSCRIBED)} <= names
        assert str(Event.VOICE_REJECTED) in names
        for name, properties in telemetry.events:
            if name.startswith("voice_"):
                assert not set(properties) & FORBIDDEN_PROPERTIES, (name, properties)
        received = telemetry.properties_for(Event.ANSWER_RECEIVED)
        assert received[-1]["modality"] == "spoken"
