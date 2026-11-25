"""The voice stage: a voice message becomes text before routing (ADR 0021).

It runs in the handler, in the same run, before the router sees the event
(decision 4). It either replies and stops, or hands back a copy of the event
whose text is the transcript and whose payload is marked ``spoken``, so every
owner downstream routes it exactly as typed text, except where the marker
matters: a spoken reply never confirms anything (decision 5), and a spoken
multiple choice answer goes through the letter normaliser (decision 8).

The checks run cheapest first, so a note that will be refused costs nothing:
duration, the typed-reply guard, the spend scope and its ceiling, and the run's
voice budget all come before the download and the vendor call.

Writes follow the handler's rule. The transcript is described as a domain
write and lands in the run's transaction. The spend row is the one exception,
written in its own transaction like every gateway call (ADR 0008 amendment),
so a run that fails after transcribing and is retried records the charge
twice, which is the true vendor cost (decision 6).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from wiser.alerts.base import AlertType
from wiser.channels.base import ChannelAdapter, ChannelError, VoiceUnavailable
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.logging import get_logger
from wiser.models import (
    CallOutcome,
    CostSource,
    DomainOp,
    DomainWrite,
    EventRecord,
    LearningStep,
    MessageReason,
    ModelCallRecord,
    ModelUsage,
    OutboundMessage,
    PlannerStep,
    RunOutcome,
    TaskSlot,
)
from wiser.owner_support import instant
from wiser.repository import insert_model_call
from wiser.speech.base import (
    SpeechAuthError,
    SpeechError,
    SpeechToText,
    SpeechTransientError,
    Transcript,
)
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

SPEECH_AUTH_STATE = "speech_auth_failed"

# Copy, kept together so the voice stays consistent.
TYPE_IT = "I can't use voice for this one. Please type your reply."
DISABLED = "Voice answers are not available right now. Please type your reply."
TOO_LONG = "That voice note is too long for me. Please send a shorter one, or type your answer."
NO_COURSE = "To start a course, please type what you would like to learn."
SEND_AGAIN = "I could not open that voice note. Please send it again, or type your answer."
UNCLEAR = "I did not catch that. Please say it again, or type your answer."
FAILED = "I could not transcribe that just now. Please type your answer."

_TYPED_ONLY_STEPS = {
    PlannerStep.AWAIT_APPROVAL: "syllabus_approval",
    PlannerStep.AWAIT_LENGTH_CHOICE: "length_choice",
}


@dataclass
class VoiceRun:
    """One run's voice budget (parameter 59), shared by every voice event in
    the batch."""

    # The elapsed-time source; injectable so a test can spend the budget.
    monotonic: Callable[[], float] = time.monotonic
    started: float = field(default=0.0)

    def __post_init__(self) -> None:
        if not self.started:
            self.started = self.monotonic()

    def elapsed(self) -> float:
        return self.monotonic() - self.started


@dataclass
class _Scope:
    budget_scope: str
    ceiling: Decimal


class VoiceStage:
    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        channel: ChannelAdapter,
        speech: SpeechToText | None,
        gateway: Any,
        telemetry: Telemetry,
        clock: Clock,
        alerter: Any | None = None,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._monotonic = monotonic or time.monotonic
        self._db = db
        self._channel = channel
        self._speech = speech
        self._gateway = gateway
        self._telemetry = telemetry
        self._alerter = alerter
        # Decision 10: after an auth failure, voice behaves as if no key were
        # set until restart, so a bad key costs one alert and no more calls.
        self._auth_failed = False
        self._auth_cleared = False

    def new_run(self) -> VoiceRun:
        """One run's voice budget, timed by this stage's time source."""
        return VoiceRun(monotonic=self._monotonic)

    @property
    def enabled(self) -> bool:
        return self._speech is not None and not self._auth_failed

    # ---------------------------------------------------------------- the stage

    async def prepare(
        self,
        event: EventRecord,
        *,
        outcome: RunOutcome,
        planner: Any,
        pctx: Any,
        sessions: Any | None,
        sctx: Any | None,
        run: VoiceRun,
        now: datetime,
    ) -> EventRecord | None:
        """The routed copy of the event, or None when the stage replied."""
        inbound_at = event.created_at or now
        duration = event.voice_duration_secs
        session_open = await planner.has_open_session(pctx)
        planner_session = pctx.session if session_open else None
        course, learning = (None, None)
        if sessions is not None and sctx is not None:
            course, learning = await sessions.view(sctx)
        course_id = course.id if course is not None else None
        expected = _expected(planner_session, course, learning)
        self._emit(Event.VOICE_RECEIVED, course_id, duration_s=duration, expected=expected)

        def reply(body: str) -> None:
            if event.chat_id is not None:
                outcome.messages.append(
                    OutboundMessage(
                        target=str(event.chat_id),
                        body=body,
                        reason=MessageReason.REPLY,
                        in_reply_to_at=inbound_at,
                    )
                )

        def rejected(reason: str, body: str) -> None:
            self._emit(Event.VOICE_REJECTED, course_id, reason=reason, duration_s=duration)
            reply(body)

        if not self.enabled:
            rejected("disabled", DISABLED)
            return None
        if duration is not None and duration > self._settings.voice_max_duration_seconds:
            rejected("too_long", TOO_LONG)
            return None
        state = self._typed_reply_state(planner_session, course, now=now)
        if state is not None:
            self._emit(Event.VOICE_REFUSED, course_id, state=state)
            reply(TYPE_IT)
            return None
        scope = self._scope(planner_session, course)
        if scope is None:
            rejected("no_course", NO_COURSE)
            return None
        if not await self._affordable(scope, duration):
            rejected("ceiling", TYPE_IT)
            return None
        if run.elapsed() >= self._settings.voice_run_budget_seconds:
            rejected("run_budget", SEND_AGAIN)
            return None
        if not event.voice_file_id:
            rejected("file_unavailable", SEND_AGAIN)
            return None

        try:
            audio = await self._channel.download_voice(event.voice_file_id)
        except VoiceUnavailable:
            rejected("file_unavailable", SEND_AGAIN)
            return None
        except ChannelError as exc:
            self._emit(Event.VOICE_FAILED, course_id, error_class=type(exc).__name__, attempts=0)
            reply(FAILED)
            return None

        transcript = await self._transcribe(audio, course_id=course_id, run=run)
        if transcript is None:
            reply(FAILED)
            return None
        await self._record_spend(scope, transcript, duration)
        outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_TRANSCRIPT,
                payload={
                    "event_id": event.id,
                    "transcript": transcript.text,
                    "confidence": round(transcript.confidence, 4),
                    "vendor": transcript.vendor,
                },
            )
        )
        if not transcript.text:
            rejected("empty", UNCLEAR)
            return None
        if transcript.confidence < self._settings.voice_confidence_threshold:
            rejected("low_confidence", UNCLEAR)
            return None

        echo = transcript.text
        limit = self._settings.voice_echo_chars
        if len(echo) > limit:
            echo = echo[:limit].rstrip() + "..."
        reply(f'Heard: "{echo}"')
        # Decision 5: slash commands are never read from a transcript.
        text = transcript.text.lstrip("/ ").strip()
        return replace(event, text=text, payload={**event.payload, "spoken": True})

    # ---------------------------------------------------------------- checks

    def _typed_reply_state(self, planner_session: Any, course: Any, *, now: datetime) -> str | None:
        """Decision 5. A short confirmation still inside its window needs a
        typed reply. A lapsed one does not block voice: the transcript is
        routed and the owner clears it as it would for text. A pending re-plan
        is handled by the router, which never sends a spoken event to the
        re-plan approval gate."""
        if planner_session is not None:
            state = _TYPED_ONLY_STEPS.get(planner_session.step)
            if state is not None:
                return state
        if course is None:
            return None
        pending = course.pending_request
        if pending:
            created = instant(pending.get("created_at"))
            window = timedelta(minutes=self._settings.verifier_confirm_minutes)
            if created is not None and now - created <= window:
                return "verify_pending"
        if course.end_requested_at is not None:
            window = timedelta(minutes=self._settings.end_course_confirm_minutes)
            if now - course.end_requested_at <= window:
                return "end_course"
        return None

    def _scope(self, planner_session: Any, course: Any) -> _Scope | None:
        """Decision 6: the scope in force. Intake spends on the planning scope,
        a course on its run scope, and with neither there is nothing to charge
        and nothing for a transcript to do."""
        if planner_session is not None:
            ceiling = planner_session.ceiling_usd
            return _Scope(
                budget_scope=planner_session.budget_scope,
                ceiling=ceiling if ceiling is not None else self._settings.course_spend_ceiling_usd,
            )
        if course is not None:
            ceiling = course.run_ceiling_usd
            return _Scope(
                budget_scope=course.run_scope or f"run-course-{course.id}",
                ceiling=ceiling if ceiling is not None else self._settings.course_run_ceiling_usd,
            )
        return None

    async def _affordable(self, scope: _Scope, duration: int | None) -> bool:
        estimate = self._cost(duration)
        try:
            spent = await self._gateway.spend(scope.budget_scope)
        except Exception:
            log.exception("could not read spend before a transcription")
            return False
        return spent + estimate < scope.ceiling

    # ---------------------------------------------------------------- vendor

    async def _transcribe(
        self, audio: bytes, *, course_id: int | None, run: VoiceRun
    ) -> Transcript | None:
        assert self._speech is not None  # noqa: S101  enabled was checked
        attempts = 0
        started = time.monotonic()
        while True:
            attempts += 1
            try:
                transcript = await self._speech.transcribe(audio)
            except SpeechAuthError as exc:
                await self._auth_failure(exc)
                self._emit(
                    Event.VOICE_FAILED, course_id, error_class=type(exc).__name__, attempts=attempts
                )
                return None
            except SpeechTransientError as exc:
                retry = (
                    attempts < self._settings.voice_max_attempts
                    and run.elapsed() < self._settings.voice_run_budget_seconds
                )
                if retry:
                    continue
                self._emit(
                    Event.VOICE_FAILED, course_id, error_class=type(exc).__name__, attempts=attempts
                )
                return None
            except SpeechError as exc:
                self._emit(
                    Event.VOICE_FAILED, course_id, error_class=type(exc).__name__, attempts=attempts
                )
                return None
            await self._auth_recovered()
            self._emit(
                Event.VOICE_TRANSCRIBED,
                course_id,
                duration_s=transcript.duration_secs,
                confidence=round(transcript.confidence, 2),
                latency_ms=int((time.monotonic() - started) * 1000),
                attempts=attempts,
            )
            return transcript

    async def _auth_failure(self, exc: SpeechAuthError) -> None:
        self._auth_failed = True
        log.error("the speech to text key was rejected; voice is off until restart")
        if self._alerter is None:
            return
        try:
            await self._alerter.raise_on_transition(
                SPEECH_AUTH_STATE,
                unhealthy=True,
                alert_type=AlertType.SPEECH_AUTH,
                subject="Wiser: the ElevenLabs key was rejected",
                body=(
                    "Voice answers are off until the key is fixed and the process restarts. "
                    f"The vendor said: {exc}"
                ),
            )
        except Exception:
            log.exception("could not raise the speech auth alert")

    async def _auth_recovered(self) -> None:
        if self._auth_cleared or self._alerter is None:
            return
        self._auth_cleared = True
        try:
            await self._alerter.raise_on_transition(
                SPEECH_AUTH_STATE,
                unhealthy=False,
                alert_type=AlertType.SPEECH_AUTH,
                subject="",
                body="",
            )
        except Exception:
            log.exception("could not clear the speech auth state")

    # ----------------------------------------------------------------- spend

    def _cost(self, duration: float | int | None) -> Decimal:
        seconds = Decimal(str(duration or 0))
        return (seconds * self._settings.voice_cost_usd_per_hour / Decimal(3600)).quantize(
            Decimal("0.000001")
        )

    async def _record_spend(
        self, scope: _Scope, transcript: Transcript, duration: int | None
    ) -> None:
        seconds = transcript.duration_secs if transcript.duration_secs is not None else duration
        record = ModelCallRecord(
            budget_scope=scope.budget_scope,
            task_slot=TaskSlot.TRANSCRIBE,
            model=self._settings.voice_model,
            outcome=CallOutcome.OK,
            usage=ModelUsage(cost_usd=self._cost(seconds), cost_source=CostSource.TABLE),
        )
        try:
            async with self._db.transaction() as conn:
                await insert_model_call(conn, record, now=self._clock.now())
        except Exception:
            log.exception("could not record transcription spend")

    def _emit(self, event: Event, course_id: int | None, **properties: Any) -> None:
        self._telemetry.emit(event, {"course_id": course_id, **properties})


def _expected(planner_session: Any, course: Any, learning: Any) -> str:
    if planner_session is not None:
        return "confirmation" if planner_session.step in _TYPED_ONLY_STEPS else "intake"
    if course is None:
        return "none"
    if learning is not None and learning.step in (LearningStep.QUESTION, LearningStep.GRADING):
        return "quiz_answer"
    return "free_form"
