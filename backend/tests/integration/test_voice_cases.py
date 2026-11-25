"""Voice answers integration cases.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_voice-answers_1.md.
A course is approved through the real planner, the session engine runs it,
and voice notes enter the inbox as the transport would put them there. The
speech adapter and the channel's download are fakes, scripted per test.
"""

from __future__ import annotations

import logging
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from wiser.channels.base import VoiceUnavailable
from wiser.models import EventKind, NormalisedUpdate, SearchHit, TaskSlot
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
    TOPIC_EXTRACT,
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
        self, worker, db, clock, settings, model_client, search_adapter, speech, telemetry,
        caplog,
    ):  # fmt: skip
        caplog.set_level(logging.DEBUG)
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        speech.say("mumble", confidence=0.1)
        await speak(worker, db, clock, settings)
        speech.say(await correct_letter(db))
        await speak(worker, db, clock, settings, file_id="voice-2")
        names = {name for name, _ in telemetry.events}
        assert {str(Event.VOICE_RECEIVED), str(Event.VOICE_TRANSCRIBED)} <= names
        assert str(Event.VOICE_REJECTED) in names
        for name, properties in telemetry.raw:
            if name.startswith("voice_"):
                assert not set(properties) & FORBIDDEN_PROPERTIES, (name, properties)
        received = telemetry.properties_for(Event.ANSWER_RECEIVED)
        assert received[-1]["modality"] == "spoken"
        # VA-AC-15's log half: no transcript and no file id in any log line.
        assert caplog.records, "the capture saw Wiser's logs"
        for text in ("mumble", "voice-2"):
            assert text not in caplog.text, text
            for record in caplog.records:
                assert text not in str(record.__dict__), (text, record.getMessage())


# ------------------------------------------------------------------------------
# Blocking gaps closed on 2026-11-25 after the Phase 5 coverage audit.


async def at_checkin(worker, db, clock, settings, model_client, search_adapter) -> None:
    """A course with its first session open at the check-in, where a typed
    question is answered as a free-form question (SE-AC-17)."""
    await approve_course(worker, db, clock, settings, model_client, search_adapter)
    await reach_checkin(worker, db, clock, settings)


async def intake_started(worker, db, clock, settings, model_client, *, days: int = 3) -> None:
    model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=days, topics=3))
    model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload(topics=3))
    script_minutes(model_client, 30)
    await inject(db, clock, "/setup Postgres advisory locks")
    await drive(worker, db, clock, settings=settings, limit=4)


async def planner_row(db) -> dict:
    row = await db.fetchrow("select step, intake, data from planner_sessions order by id desc")
    return dict(row)


class TestCase7UntrustedTranscriptsElsewhere:
    """VA-AC-3 at intake and at a free-form question (plan case 7)."""

    async def test_an_untrusted_intake_answer_changes_nothing(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        await intake_started(worker, db, clock, settings, model_client)
        before = await planner_row(db)
        speech.say("mmm beginner maybe", confidence=0.2)
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.UNCLEAR]
        assert await planner_row(db) == before
        assert model_client.calls_for(str(TaskSlot.INTAKE_EXTRACTION)) == []

    async def test_an_untrusted_free_form_question_is_not_answered(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        await at_checkin(worker, db, clock, settings, model_client, search_adapter)
        before = await db.fetchrow("select step, status from learning_sessions")
        speech.say("", confidence=0.9)
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.UNCLEAR]
        assert model_client.calls_for(str(TaskSlot.FREEFORM_ANSWER)) == []
        assert await db.fetchrow("select step, status from learning_sessions") == before


class TestCase8MoreConfirmations:
    """VA-AC-4 for the length choice and a verifier pending request."""

    async def test_a_spoken_choice_never_answers_the_length_conversation(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=40, topics=3))
        script_minutes(model_client, 30)
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ("beginner", "ship a feature", "30"):
            await drive(worker, db, clock, settings=settings, limit=4)
            await inject(db, clock, answer)
        await drive(worker, db, clock, settings=settings, limit=4)
        before = await planner_row(db)
        assert before["step"] == "await_length_choice"

        speech.say("proceed")
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.TYPE_IT]
        assert speech.calls == []
        assert await planner_row(db) == before

    async def test_a_spoken_pick_never_answers_a_pending_verifier_request(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        search_adapter.set_default_results(
            [
                SearchHit(
                    url="https://c.example.com/guide", title="A better guide", score=0.96,
                    text=TOPIC_EXTRACT,
                ),
                SearchHit(
                    url="https://d.example.com/notes", title="Clear notes", score=0.94,
                    text=TOPIC_EXTRACT,
                ),
            ]
        )  # fmt: skip
        model_client.script(
            str(TaskSlot.VERIFY_GRADE),
            {
                "verdict": "skip",
                "justification": "Judged skip: off topic for this course.",
                "core_ideas": ["Locks are advisory.", "Held per session.", "Release them."],
            },
        )
        await inject(db, clock, "/verify 2")
        await drive(worker, db, clock, settings=settings)
        pending = await db.fetchval("select pending_request from courses")
        assert pending["kind"] == "alternatives_pick"
        items = await db.fetchval("select count(*) from read_list_items")

        speech.say("one")
        bodies = await speak(worker, db, clock, settings)
        assert bodies == [voice_copy.TYPE_IT]
        assert speech.calls == []
        assert await db.fetchval("select pending_request from courses") == pending
        assert await db.fetchval("select count(*) from read_list_items") == items


class TestCase8PendingReplan:
    """VA-AC-5: a pending re-plan is never approved by voice, and a spoken
    quiz answer during it is graded normally."""

    async def test_a_spoken_yes_leaves_the_proposal_pending(
        self, worker, db, clock, settings, model_client, search_adapter, speech
    ):
        from datetime import timedelta

        from wiser.dev_seed import seed_progress

        await approve_course(
            worker, db, clock, settings, model_client, search_adapter, days=14, topics=4
        )
        await seed_progress(db, settings, now=clock.now(), sessions=5, band="wrong")
        rows = await db.fetch("select position, scheduled_day from topics order by position")
        current = {r["position"]: r["scheduled_day"] for r in rows}
        remaining = {p: d for p, d in current.items() if d > 5}
        model_client.script(
            str(TaskSlot.REPLAN),
            {
                "topics": [{"position": p, "scheduled_day": d + 1} for p, d in remaining.items()],
                "reinforce": [1],
                "estimated_days": 15,
                "explanation": "A slower pace for the second half.",
            },
        )
        from support.sessions import fire_timers

        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert await db.fetchval("select status from replan_proposals") == "pending"

        speech.say("yes, approve it")
        bodies = await speak(worker, db, clock, settings)
        assert bodies[0] == 'Heard: "yes, approve it"'
        assert model_client.calls_for(str(TaskSlot.APPROVAL_INTENT)) == []
        assert await db.fetchval("select status from replan_proposals") == "pending"

        checkin = await db.fetchval(
            "select min(due_at) from timers where status = 'pending' and kind = 'session'"
        )
        clock.set(checkin + timedelta(seconds=1))
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        script_lesson(model_client)
        script_questions(model_client, 1)
        await inject(db, clock, "ready")
        await drive(worker, db, clock, settings=settings)
        before = await answers(db)
        speech.say(await correct_letter(db))
        await speak(worker, db, clock, settings, file_id="voice-2")
        assert await answers(db) == before + 1
        band = await db.fetchval("select band from quiz_answers order by id desc limit 1")
        assert band == "correct"
        assert await db.fetchval("select status from replan_proposals") == "pending"


class TestCase12RunBudget:
    """VA-AC-10: voice work fits the run (parameter 59). Five notes in one
    batch, each transcription stalling 30 seconds on a scripted clock."""

    async def test_notes_past_the_budget_are_asked_for_again(
        self, db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner,
        verifier, adapter, gateway, model_client, search_adapter, speech,
    ):  # fmt: skip
        elapsed = [0.0]

        class StallingSpeech(FakeSpeechToText):
            async def transcribe(self, audio, *, filename="voice.ogg"):
                elapsed[0] += 30.0
                return await speech.transcribe(audio, filename=filename)

        stage = VoiceStage(
            settings=settings, db=db, channel=adapter, speech=StallingSpeech(), gateway=gateway,
            telemetry=telemetry, clock=clock, alerter=alerter, monotonic=lambda: elapsed[0],
        )  # fmt: skip
        worker = make_worker(
            db, settings, clock, telemetry, alerter, planner, sessions,
            (nudger, replanner, verifier), stage,
        )  # fmt: skip
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        after = await last_outbox_id(db)
        for index in range(5):
            await inject_voice(db, clock, file_id=f"stall-{index}")
            clock.advance(seconds=0.01)
        await drive(worker, db, clock, settings=settings)

        assert len(speech.calls) == 2, "the budget stops transcription after 60 seconds"
        bodies = await outbox_bodies(db, after=after)
        assert bodies.count(voice_copy.SEND_AGAIN) == 3
        assert elapsed[0] <= settings.voice_run_budget_seconds < 120
        undone = await db.fetchval(
            "select count(*) from events where kind = 'voice' and status <> 'done'"
        )
        assert undone == 0
        reasons = [p["reason"] for p in telemetry.properties_for(Event.VOICE_REJECTED)]
        assert reasons.count("run_budget") == 3


class TestCase14NoKeyThroughTheFactory:
    """VA-AC-13 through the factory the runtime uses, not a stage built
    with None."""

    async def test_no_key_warns_once_and_every_note_gets_the_type_it_reply(
        self, db, clock, settings, telemetry, alerter, planner, sessions, nudger, replanner,
        verifier, adapter, gateway, model_client, search_adapter, caplog,
    ):  # fmt: skip
        import logging

        from wiser.factories import build_speech

        settings.elevenlabs_api_key = ""
        with caplog.at_level(logging.WARNING, logger="wiser.factories"):
            speech_adapter = build_speech(settings)
        assert speech_adapter is None
        warnings = [r for r in caplog.records if "ElevenLabs" in r.getMessage()]
        assert len(warnings) == 1
        stage = VoiceStage(
            settings=settings, db=db, channel=adapter, speech=speech_adapter, gateway=gateway,
            telemetry=telemetry, clock=clock, alerter=alerter,
        )  # fmt: skip
        worker = make_worker(
            db, settings, clock, telemetry, alerter, planner, sessions,
            (nudger, replanner, verifier), stage,
        )  # fmt: skip
        await open_question(worker, db, clock, settings, model_client, search_adapter)
        for index in range(2):
            bodies = await speak(worker, db, clock, settings, file_id=f"voice-{index}")
            assert bodies == [voice_copy.DISABLED]
        assert adapter.voice_downloads == []
        assert await transcribe_rows(db) == []


class TestCase16SpokenFreeFormQuestion:
    """VA-AC-20: a spoken free-form question is answered as the typed one
    would be, on the course run scope."""

    async def test_a_spoken_question_is_answered_and_charged_to_the_run(
        self, worker, db, clock, settings, model_client, search_adapter, speech, telemetry
    ):
        await at_checkin(worker, db, clock, settings, model_client, search_adapter)
        before = await db.fetchrow("select step, status from learning_sessions")
        model_client.script(
            str(TaskSlot.FREEFORM_ANSWER), {"answer": "Because of the reading.", "grounded": True}
        )
        speech.say("why do advisory locks exist?")
        bodies = await speak(worker, db, clock, settings)
        assert bodies[0] == 'Heard: "why do advisory locks exist?"'
        assert "Because of the reading." in bodies
        assert await db.fetchrow("select step, status from learning_sessions") == before
        assert telemetry.properties_for(Event.FREEFORM_QUESTION_ANSWERED)
        course = await db.fetchrow("select id, run_scope from courses")
        run_scope = course["run_scope"] or f"run-course-{course['id']}"
        scopes = await db.fetch(
            "select task_slot, budget_scope from model_calls where task_slot = any($1::text[])",
            [str(TaskSlot.TRANSCRIBE), str(TaskSlot.FREEFORM_ANSWER)],
        )
        assert {r["task_slot"] for r in scopes} == {
            str(TaskSlot.TRANSCRIBE),
            str(TaskSlot.FREEFORM_ANSWER),
        }
        assert {r["budget_scope"] for r in scopes} == {run_scope}


ALL_VENDORS = {
    "elevenlabs_api_key": "el-key-for-the-optional-vendor-test",
    "composio_api_key": "composio-key-for-the-optional-vendor-test",
    "octen_api_key": "octen-key-for-the-optional-vendor-test",
    "supabase_url": "https://project.supabase.example",
    "dashboard_email": "learner@example.com",
}


class TestCase18EachVendorOptional:
    """P5-AC-5 (and VA-AC-13's production half): with any one of the Phase 5
    vendor settings absent, the whole runtime builds in production and only
    that feature is off. No vendor is called: building makes no request."""

    @pytest.mark.parametrize("absent", ["elevenlabs", "composio", "octen", "supabase"])
    async def test_the_runtime_builds_in_production_without_it(
        self, db, settings, tmp_path, monkeypatch, absent
    ):
        import httpx
        from fastapi import FastAPI

        from wiser import runtime as runtime_module
        from wiser.api.dashboard import build_dashboard_router

        # build_runtime reconfigures the root logger; keep pytest's capture.
        monkeypatch.setattr(runtime_module, "configure_logging", lambda *a, **k: None)
        values = dict(ALL_VENDORS)
        if absent == "supabase":
            values["supabase_url"] = ""
        else:
            values[f"{absent}_api_key"] = ""
        production = settings.model_copy(
            update={
                **values,
                "environment": "production",
                "openrouter_api_key": "openrouter-key-for-the-optional-vendor-test",
                "exa_api_key": "exa-key-for-the-optional-vendor-test",
                "course_files_dir": tmp_path,
            }
        )
        runtime = await runtime_module.build_runtime(production)
        try:
            # Every Phase 1 to 4 owner is built.
            for part in ("planner", "sessions", "nudges", "replans", "verifier"):
                assert getattr(runtime, part) is not None, part
            assert (runtime.speech is None) is (absent == "elevenlabs")
            assert runtime.voice is not None
            assert runtime.voice.enabled is (absent != "elevenlabs")
            assert (runtime.calendar is None) is (absent == "composio")
            assert (runtime.fallback_search is None) is (absent == "octen")
            app = FastAPI()
            app.include_router(
                build_dashboard_router(
                    production, db=runtime.db, clock=runtime.clock, telemetry=runtime.telemetry
                )
            )
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                me = await client.get("/api/dashboard/me")
            # No token: 503 without Supabase, 401 with it.
            assert me.status_code == (503 if absent == "supabase" else 401)
        finally:
            await runtime.aclose()
