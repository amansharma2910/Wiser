"""Voice answers: unit and contract cases.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_voice-answers_1.md.
Fast, no Postgres: the confidence rule, the spoken-letter normaliser, the
typed-reply guard, cost arithmetic, the router's spoken marker, and the two
vendor edges (Telegram's file download and ElevenLabs) through recorded
responses on ``httpx.MockTransport``.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from wiser.channels.base import ChannelTransientError, VoiceUnavailable
from wiser.channels.telegram import TelegramAdapter
from wiser.config import Settings
from wiser.models import GradeBand, LearningStep, PlannerStep
from wiser.session.state import grade_choice, normalise_spoken_choice
from wiser.speech.base import (
    SpeechAuthError,
    SpeechError,
    SpeechTransientError,
    confidence_from_words,
)
from wiser.speech.elevenlabs import ElevenLabsSpeechToText
from wiser.speech.stage import VoiceStage
from wiser.telemetry.base import MemoryTelemetry

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
TOKEN = "123456:SECRET-bot-token"


def stage(**overrides) -> VoiceStage:
    settings = Settings(_env_file=None, **overrides)
    return VoiceStage(
        settings=settings,
        db=None,
        channel=None,
        speech=None,
        gateway=None,
        telemetry=MemoryTelemetry(),
        clock=SimpleNamespace(now=lambda: NOW),
    )


class TestCase1Confidence:
    """VA-AC-3: the exponential of the mean word logprob, words only."""

    def test_the_mean_of_word_logprobs_only(self):
        words = [
            {"text": "advisory", "type": "word", "logprob": -0.1},
            {"text": " ", "type": "spacing", "logprob": -9.0},
            {"text": "(laughs)", "type": "audio_event", "logprob": -9.0},
            {"text": "locks", "type": "word", "logprob": -0.3},
        ]
        assert confidence_from_words(words) == pytest.approx(math.exp(-0.2))

    def test_no_words_means_no_confidence(self):
        assert confidence_from_words([]) == 0.0
        assert confidence_from_words([{"type": "spacing", "logprob": -0.1}]) == 0.0


class TestCase2SpokenLetters:
    """VA-AC-2: spoken forms of a letter grade as the letter; ambiguity does not."""

    OPTIONS = ["Shared", "Exclusive", "Advisory", "Row level"]

    @pytest.mark.parametrize("spoken", ["B", "b.", "option B", "bee", "It's B.", "the answer is B"])
    def test_each_spoken_form_grades_as_the_letter(self, spoken):
        choice = normalise_spoken_choice(spoken)
        assert grade_choice(choice, self.OPTIONS, "b") is GradeBand.CORRECT

    @pytest.mark.parametrize("spoken", ["B or C", "I am not sure", "maybe the second one"])
    def test_ambiguous_speech_names_no_option(self, spoken):
        assert grade_choice(normalise_spoken_choice(spoken), self.OPTIONS, "b") is None

    def test_a_spoken_option_text_still_matches(self):
        assert grade_choice(normalise_spoken_choice("Advisory."), self.OPTIONS, "c") is (
            GradeBand.CORRECT
        )


class TestCase3TypedReplyGuard:
    """VA-AC-4 and VA-AC-6: short confirmations inside their window only."""

    def test_planner_approval_and_length_choice_need_typing(self):
        voice = stage()
        for step, state in (
            (PlannerStep.AWAIT_APPROVAL, "syllabus_approval"),
            (PlannerStep.AWAIT_LENGTH_CHOICE, "length_choice"),
        ):
            planner_session = SimpleNamespace(step=step)
            assert voice._typed_reply_state(planner_session, None, now=NOW) == state

    def test_a_verify_request_blocks_only_inside_its_window(self):
        voice = stage(verifier_confirm_minutes=10)
        inside = SimpleNamespace(
            pending_request={"created_at": (NOW - timedelta(minutes=5)).isoformat()},
            end_requested_at=None,
        )
        lapsed = SimpleNamespace(
            pending_request={"created_at": (NOW - timedelta(minutes=11)).isoformat()},
            end_requested_at=None,
        )
        assert voice._typed_reply_state(None, inside, now=NOW) == "verify_pending"
        assert voice._typed_reply_state(None, lapsed, now=NOW) is None

    def test_an_end_request_blocks_only_inside_its_window(self):
        voice = stage(end_course_confirm_minutes=10)
        inside = SimpleNamespace(pending_request=None, end_requested_at=NOW - timedelta(minutes=2))
        lapsed = SimpleNamespace(pending_request=None, end_requested_at=NOW - timedelta(hours=1))
        assert voice._typed_reply_state(None, inside, now=NOW) == "end_course"
        assert voice._typed_reply_state(None, lapsed, now=NOW) is None

    def test_nothing_pending_blocks_nothing(self):
        course = SimpleNamespace(pending_request=None, end_requested_at=None)
        planner_session = SimpleNamespace(step=PlannerStep.COLLECT_INTAKE)
        assert stage()._typed_reply_state(planner_session, course, now=NOW) is None


class TestCase4Cost:
    """VA-AC-11: duration times parameter 53."""

    def test_a_minute_costs_a_sixtieth_of_the_hourly_rate(self):
        voice = stage(voice_cost_usd_per_hour=Decimal("0.20"))
        assert voice._cost(60) == Decimal("0.003333")
        assert voice._cost(180) == Decimal("0.010000")
        assert voice._cost(None) == Decimal("0")


class TestRouterSpokenMarker:
    """VA-AC-5: the re-plan approval gate never takes a spoken message."""

    async def test_a_spoken_approval_goes_to_the_session_engine(self):
        from wiser.worker.handler import Handler

        class Owner:
            async def has_pending(self, ctx):
                return True

            async def has_read_list(self, ctx):
                return False

        class Sessions:
            async def view(self, ctx):
                course = SimpleNamespace(pending_request=None, end_requested_at=None)
                return course, SimpleNamespace(step=LearningStep.LESSON)

        handler = Handler(None, Sessions(), replans=Owner(), verifier=Owner())
        typed = SimpleNamespace(text="looks good", payload={})
        spoken = SimpleNamespace(text="looks good", payload={"spoken": True})
        octx = {"replan": None, "verifier": None}
        assert await handler._route_live_text(typed, "looks good", None, octx) == "replan"
        assert await handler._route_live_text(spoken, "looks good", None, octx) == "session"


# ------------------------------------------------------------ contract


def _file_path(path: str) -> dict:
    return {"ok": True, "result": {"file_path": path}}


def _telegram(handler) -> TelegramAdapter:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TelegramAdapter(TOKEN, api_base="https://api.telegram.test", client=client)


class TestCase19TelegramDownload:
    """VA-AC-8 and VA-AC-15: the file, an expired file, and no token in errors."""

    async def test_get_file_then_the_file_bytes(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/getFile"):
                assert json.loads(request.content) == {"file_id": "voice-1"}
                return httpx.Response(
                    200, json={"ok": True, "result": {"file_path": "voice/1.oga"}}
                )
            assert request.url.path == f"/file/bot{TOKEN}/voice/1.oga"
            return httpx.Response(200, content=b"OggS-audio")

        assert await _telegram(handler).download_voice("voice-1") == b"OggS-audio"

    async def test_an_expired_file_id_is_voice_unavailable(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                400,
                json={"ok": False, "error_code": 400, "description": "Bad Request: wrong file_id"},
            )

        with pytest.raises(VoiceUnavailable) as raised:
            await _telegram(handler).download_voice("expired")
        assert TOKEN not in str(raised.value)

    async def test_a_missing_file_is_voice_unavailable(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/getFile"):
                return httpx.Response(
                    200, json={"ok": True, "result": {"file_path": "voice/2.oga"}}
                )
            return httpx.Response(404)

        with pytest.raises(VoiceUnavailable):
            await _telegram(handler).download_voice("voice-2")

    async def test_a_network_failure_never_quotes_the_file_address(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/getFile"):
                return httpx.Response(
                    200, json={"ok": True, "result": {"file_path": "voice/3.oga"}}
                )
            raise httpx.ConnectError(f"cannot reach {request.url}")

        with pytest.raises(ChannelTransientError) as raised:
            await _telegram(handler).download_voice("voice-3")
        assert TOKEN not in str(raised.value)
        assert raised.value.__cause__ is None
        assert raised.value.__suppress_context__


ELEVENLABS_RESPONSE = {
    "language_code": "eng",
    "language_probability": 0.98,
    "text": "An advisory lock is held per session.",
    "words": [
        {"text": "An", "start": 0.0, "end": 0.2, "type": "word", "logprob": -0.05},
        {"text": " ", "start": 0.2, "end": 0.25, "type": "spacing", "logprob": -2.0},
        {"text": "advisory", "start": 0.25, "end": 0.8, "type": "word", "logprob": -0.15},
    ],
    "audio_duration_secs": 4.2,
    "transcription_id": "t-1",
}


def _elevenlabs(handler) -> ElevenLabsSpeechToText:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ElevenLabsSpeechToText("el-key", base_url="https://el.test", client=client)


class TestCase18ElevenLabs:
    async def test_a_recorded_response_parses_to_a_transcript(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["path"] = request.url.path
            seen["key"] = request.headers.get("xi-api-key")
            seen["body"] = request.content
            return httpx.Response(200, json=ELEVENLABS_RESPONSE)

        transcript = await _elevenlabs(handler).transcribe(b"OggS-audio")
        assert seen["path"] == "/v1/speech-to-text"
        assert seen["key"] == "el-key"
        assert b'name="model_id"' in seen["body"] and b"scribe_v3" in seen["body"]
        assert b'name="language_code"' in seen["body"]
        assert b'name="file"' in seen["body"] and b"OggS-audio" in seen["body"]
        assert transcript.text == "An advisory lock is held per session."
        assert transcript.confidence == pytest.approx(math.exp(-0.1))
        assert transcript.duration_secs == 4.2
        assert transcript.vendor == "elevenlabs"

    @pytest.mark.parametrize(
        ("status", "error"),
        [
            (401, SpeechAuthError),
            (403, SpeechAuthError),
            (429, SpeechTransientError),
            (503, SpeechTransientError),
            (422, SpeechError),
        ],
    )
    async def test_status_codes_map_to_the_taxonomy(self, status, error):
        adapter = _elevenlabs(lambda request: httpx.Response(status, json={"detail": "x"}))
        with pytest.raises(error):
            await adapter.transcribe(b"audio")

    async def test_a_timeout_is_transient(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow")

        with pytest.raises(SpeechTransientError):
            await _elevenlabs(handler).transcribe(b"audio")
