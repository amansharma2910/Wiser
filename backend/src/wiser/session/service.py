"""The session engine: one bounded step per run, beside the planner.

ADR 0011 option A. A separate machine following the planner's pattern: a
Postgres record per session, one bounded step per run, continuations and
timers, with every durable change described on the run's outcome rather than
performed, so it lands in the worker's one transaction or not at all.

Three properties this file keeps, each with a criterion holding it to account:

**Commands first, then state.** A slash command is matched against one table
and never reaches a model (SE-AC-11). Inside a session, routing is
state-first: an open question means free text is its answer (ADR 0011
decision 3). No reply at any step clears or rewinds state (SE-AC-12).

**Every model call is a step with a deadline.** Grading is a continuation
queued by the reply, never a call made while handling it, so the run that
handles an answer makes zero model calls (SE-AC-14). Lessons, questions and
free-form answers are steps too.

**Vendor failures never propagate.** A model, calendar or mem0 failure is
caught, recorded, and retried on the engine's own schedule, so the event
completes and its attempt budget is untouched, exactly as ADR 0007 decision 6
requires of the planner.
"""

from __future__ import annotations

import asyncio
import json
import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from wiser.alerts.base import AlertType
from wiser.backoff import backoff_delay
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.gateway.base import ModelError, SpendCeilingError
from wiser.gateway.service import ModelGateway
from wiser.logging import get_logger
from wiser.models import (
    BAND_SCORES,
    ContinuationOwner,
    CourseRecord,
    CourseStatus,
    DomainOp,
    DomainWrite,
    EventRecord,
    FactKind,
    GradeBand,
    LearningSession,
    LearningStatus,
    LearningStep,
    MessageReason,
    OutboundMessage,
    PauseReason,
    QuestionFormat,
    QuizQuestion,
    RunOutcome,
    TaskSlot,
    TimerRequest,
)
from wiser.nudge import schedule as nudges
from wiser.nudge.policy import get_policy
from wiser.planner.files import CourseFiles
from wiser.planner.state import study_day_date
from wiser.repository import (
    all_facts,
    course_proposals,
    course_scores,
    course_subtopics,
    course_topics,
    last_miss_feedback,
    latest_graded_answer,
    learning_sessions,
    live_course,
    next_nudge_timer,
    next_session_timer,
    open_learning_session,
    pending_proposal,
    review_states,
    session_answers,
    session_questions,
    stall_nudges,
    topic_reading,
)
from wiser.session import copy as say
from wiser.session import entries, prompts
from wiser.session.memory import LearnerMemory
from wiser.session.schemas import FreeformAnswer, GradeResult, LessonDraft, QuestionSet
from wiser.session.slots import Pick, SlotPicker
from wiser.session.state import (
    SESSION_TIMER_KIND,
    Command,
    TopicSpan,
    due_reviews,
    grade_choice,
    is_confirmation,
    is_non_answer,
    is_preference,
    is_question,
    is_ready,
    is_reserved,
    local_date,
    missed,
    next_box,
    normalise_spoken_choice,
    parse_command,
    projected_end,
    redact_secrets,
    review_due,
    session_topic,
    slip_days,
    subtopic_part,
    topic_last_session,
)
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

_FORMATS = (QuestionFormat.MULTIPLE_CHOICE, QuestionFormat.EXPLAIN_BACK, QuestionFormat.APPLIED)
_GENERATING = {LearningStep.LESSON, LearningStep.QUESTIONS, LearningStep.GRADING}
# Phase 4. The steps at which a session waits on the learner, the only ones a
# nudge is ever about (ADR 0018), and the re-plan owner's timer kind.
_WAITING = {LearningStep.CHECKIN, LearningStep.QUESTION}
REPLAN_TIMER_KIND = "replan"


class InvalidOutputError(ModelError):
    """A structured output that validated but broke a rule the schema cannot
    express (QE-AC-1, ADR 0006 parameter 32). Retried, never stored."""


@dataclass
class SessionContext:
    """Per-run state. The course and its open session are loaded once and
    written once at the end of the run, like the planner's record."""

    outcome: RunOutcome
    run_id: uuid.UUID | None = None
    correlation_id: str | None = None
    deadline: float | None = None
    loaded: bool = False
    course: CourseRecord | None = None
    course_state: dict[str, Any] = field(default_factory=dict)
    session: LearningSession | None = None
    session_dirty: bool = False
    continuation_queued: bool = False
    drain_armed: bool = False
    pending_answer: dict[str, Any] | None = None
    alert_reconnect: bool = False
    # ADR 0021. True while the event in hand is a transcribed voice message.
    spoken: bool = False


class SessionEngine:
    def __init__(
        self,
        *,
        db: Database,
        gateway: ModelGateway,
        files: CourseFiles,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
        slots: SlotPicker,
        memory: LearnerMemory,
        alerter: Any | None = None,
    ) -> None:
        self._db = db
        self._gateway = gateway
        self._files = files
        self._settings = settings
        self._clock = clock
        self._telemetry = telemetry
        self._slots = slots
        self._memory = memory
        self._alerter = alerter

    @property
    def tz(self):
        return self._settings.tz

    @property
    def slots(self) -> SlotPicker:
        """Shared with the nudge and re-plan owners, which pick slots the same
        way check-ins do (ADR 0006 parameter 39)."""
        return self._slots

    # ------------------------------------------------------------ the seam

    def context(self, outcome: RunOutcome, **kwargs: Any) -> SessionContext:
        budget = self._settings.planner_step_budget_seconds
        deadline = asyncio.get_running_loop().time() + budget
        return SessionContext(outcome=outcome, deadline=deadline, **kwargs)

    async def repick_checkin(self, ctx: SessionContext, *, now: datetime) -> bool:
        """ADR 0022 decision 4 and DA-AC-9. Re-pick the course's next pending
        check-in under the settings in force, on the same local day where
        that is still ahead, otherwise on the next study day. The write
        cancels the old timer only if it is still pending and sets the new
        one only then, so a check-in the scheduler has already fired is
        delivered once and not re-picked."""
        await self._load(ctx)
        course = ctx.course
        if course is None or course.status is not CourseStatus.ACTIVE:
            return False
        async with self._db.acquire() as conn:
            pending = await next_session_timer(conn, course.id)
        if pending is None:
            return False
        raw = pending["payload"]
        payload = dict(raw) if isinstance(raw, dict) else json.loads(raw)
        day = pending["due_at"].astimezone(self.tz).date()
        pick = await self._slots.pick_on(course, day, purpose="next")
        if pick.at <= now:
            pick = await self._slots.next_checkin(course, now=now, purpose="next")
        payload.update(planned_at=pick.at.isoformat(), slot_source=pick.source)
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.REPICK_TIMER,
                payload={
                    "timer_id": pending["id"],
                    "kind": SESSION_TIMER_KIND,
                    "due_at": pick.at.isoformat(),
                    "payload": payload,
                },
            )
        )
        return True

    async def course_live(self, ctx: SessionContext) -> bool:
        await self._load(ctx)
        return ctx.course is not None

    def observe(self, ctx: SessionContext, changes: dict[str, Any]) -> None:
        """A Phase 4 owner changed the course earlier in this run. Reflect it
        in memory, so later events in the batch see it (a missed pause, a
        pending request), and drop this engine's own pending write of the same
        columns, because the owner's change is the newer one. Known limit
        closed on 2026-11-24."""
        from dataclasses import replace

        if ctx.course is None or not changes:
            return
        known = {k: v for k, v in changes.items() if hasattr(ctx.course, k)}
        if "status" in known:
            known["status"] = CourseStatus(known["status"])
        for key in known:
            ctx.course_state.pop(key, None)
        ctx.course = replace(ctx.course, **known)

    async def view(self, ctx: SessionContext) -> tuple[CourseRecord | None, LearningSession | None]:
        """The live course and its open session, for the router's Phase 4
        gates (ADR 0017 decision 3). Read-only."""
        await self._load(ctx)
        return ctx.course, ctx.session

    async def takes(self, event: EventRecord, ctx: SessionContext) -> bool:
        """ADR 0011 decision 1, the session engine's half of the router."""
        if event.source.value == "internal":
            return event.payload.get("owner") == str(ContinuationOwner.SESSION)
        if event.source.value == "timer":
            return str(event.payload.get("timer_kind")) == SESSION_TIMER_KIND
        text = (event.text or "").strip()
        if not text or is_reserved(text):
            return False
        return await self.course_live(ctx)

    async def handle(self, event: EventRecord, ctx: SessionContext, *, now: datetime) -> bool:
        await self._load(ctx)
        if event.source.value == "internal":
            await self._handle_continuation(event, ctx, now=now)
            return True
        if event.source.value == "timer":
            await self._handle_timer(event, ctx, now=now)
            return True
        if ctx.course is None:
            return False
        await self._handle_message(event, ctx, now=now)
        return True

    async def finish(self, ctx: SessionContext, *, now: datetime) -> None:
        if ctx.alert_reconnect and self._alerter is not None:
            # SP-AC-5's one alert email, beside the one Telegram message. The
            # request is remembered on the connection row, so neither repeats.
            await self._alerter.raise_alert(
                AlertType.CALENDAR_DISCONNECTED,
                "Wiser: calendar disconnected",
                "The calendar connection was refused or is no longer active. Check-ins use the "
                "fixed slot until the calendar is reconnected from the dashboard.",
            )
        course = ctx.course
        if course is not None and ctx.course_state:
            ctx.outcome.writes.append(
                DomainWrite(
                    op=DomainOp.SAVE_COURSE_STATE,
                    payload={"course_id": course.id, "state": _jsonable(ctx.course_state)},
                )
            )
        session = ctx.session
        if session is not None and ctx.session_dirty:
            ctx.outcome.writes.append(
                DomainWrite(
                    op=DomainOp.SAVE_LEARNING_SESSION,
                    payload={
                        "course_id": session.course_id,
                        "session_index": session.session_index,
                        "status": session.status.value,
                        "step": session.step.value,
                        "started_at": _iso(session.started_at),
                        "closed_at": _iso(session.closed_at),
                        "missed": session.missed,
                        "step_attempts": session.step_attempts,
                        "last_error": session.last_error,
                        "data": session.data,
                        "last_progress_at": _iso(session.last_progress_at),
                    },
                )
            )

    # ----------------------------------------------------------- loading

    async def _load(self, ctx: SessionContext) -> None:
        if ctx.loaded:
            return
        async with self._db.acquire() as conn:
            ctx.course = await live_course(conn)
            if ctx.course is not None:
                ctx.session = await open_learning_session(conn, ctx.course.id)
        ctx.loaded = True

    def _set_course(self, ctx: SessionContext, **changes: Any) -> None:
        """Record course changes for finish() and keep the in-memory view in
        step, so later events in the same batch see them."""
        from dataclasses import replace

        ctx.course_state.update(changes)
        assert ctx.course is not None  # noqa: S101  narrowed by every caller
        known = {k: v for k, v in changes.items() if hasattr(ctx.course, k)}
        if "status" in known:
            known["status"] = CourseStatus(known["status"])
        ctx.course = replace(ctx.course, **known)

    def _touch(self, ctx: SessionContext) -> None:
        ctx.session_dirty = True

    # ------------------------------------------------------- continuations

    async def _handle_continuation(
        self, event: EventRecord, ctx: SessionContext, *, now: datetime
    ) -> None:
        payload = event.payload
        purpose = payload.get("purpose")
        if purpose == "start":
            await self._start_course(ctx, now=now)
            return
        course = ctx.course
        if course is None or payload.get("course_id") != course.id:
            # The course ended or moved on since this was queued. An ended
            # course's grading in flight lands here and does nothing (SE-AC-26).
            log.info("a session continuation outlived its course")
            return
        if purpose == "freeform":
            await self._step_freeform(ctx, payload, now=now)
            return
        if purpose == "inbound":
            # ADR 0017 decision 4. A message a Phase 4 classifier found
            # nothing in, handled exactly as it would have been without the
            # gate, once.
            inbound_at = _instant(payload.get("inbound_at")) or now
            await self._handle_text(ctx, str(payload.get("text") or ""), inbound_at, now=now)
            return
        session = ctx.session
        if (
            session is None
            or session.session_index != payload.get("session_index")
            or session.step.value != payload.get("step")
        ):
            return
        if course.status is CourseStatus.PAUSED:
            # Resumed by /resume, which re-queues the step.
            return
        await self._run_step(ctx, now=now)

    async def _run_step(self, ctx: SessionContext, *, now: datetime) -> None:
        session = ctx.session
        assert session is not None  # noqa: S101  checked by the caller
        step = session.step
        try:
            if step is LearningStep.LESSON:
                await self._step_lesson(ctx, now=now)
            elif step is LearningStep.QUESTIONS:
                await self._step_questions(ctx, now=now)
            elif step is LearningStep.GRADING:
                await self._step_grading(ctx, now=now)
        except SpendCeilingError as exc:
            await self._pause_for_spend(ctx, exc, now=now)
        except (ModelError, TimeoutError) as exc:
            self._step_failed(ctx, exc, now=now)

    # ---------------------------------------------------------------- start

    async def _start_course(self, ctx: SessionContext, *, now: datetime) -> None:
        """Session-engine M1. Approval schedules exactly one first check-in."""
        course = ctx.course
        if course is None:
            log.warning("a start continuation arrived with no live course")
            return
        async with self._db.acquire() as conn:
            pending = await next_session_timer(conn, course.id)
            existing = await learning_sessions(conn, course.id)
        if pending is not None or existing:
            return
        pick = await self._slots.first_checkin(course, now=now)
        self._schedule_checkin(ctx, course, index=1, pick=pick)
        self._handle_reconnect(ctx, pick, now=now)
        self._say(ctx, f"Your first check-in: {self._when(pick.at)}.")
        # ADR 0019 decision 2. The weekly clock belongs to the re-plan owner.
        self._signal_replan(ctx, purpose="started")

    def _schedule_checkin(
        self, ctx: SessionContext, course: CourseRecord, *, index: int, pick: Pick
    ) -> None:
        ctx.outcome.timers.append(
            TimerRequest(
                kind=SESSION_TIMER_KIND,
                due_at=pick.at,
                payload={
                    "course_id": course.id,
                    "purpose": "checkin",
                    "session_index": index,
                    "planned_at": pick.at.isoformat(),
                    "slot_source": pick.source,
                },
            )
        )

    def _handle_reconnect(self, ctx: SessionContext, pick: Pick, *, now: datetime) -> None:
        """SP-AC-5. One reconnect message per connection failure, not one a day."""
        if not pick.reconnect:
            return
        self._say(ctx, say.CALENDAR_RECONNECT)
        ctx.outcome.writes.append(DomainWrite(op=DomainOp.SAVE_CALENDAR_REQUEST, payload={}))
        self._telemetry.emit(Event.CALENDAR_RECONNECT_REQUESTED, {"reason": pick.reason})
        ctx.alert_reconnect = True

    # ---------------------------------------------------------------- timers

    async def _handle_timer(
        self, event: EventRecord, ctx: SessionContext, *, now: datetime
    ) -> None:
        payload = event.payload.get("payload") or {}
        purpose = payload.get("purpose")
        if purpose == "memory_sync":
            await self._drain_memory(ctx, now=now)
            return
        course = ctx.course
        if course is None or payload.get("course_id") != course.id:
            return
        if purpose == "checkin":
            await self._checkin_due(ctx, payload, now=now)
        elif purpose == "reminder":
            await self._reminder_due(ctx, payload, now=now)
        elif purpose == "resend":
            await self._resend_due(ctx, payload, now=now)
        elif purpose == "step_retry":
            session = ctx.session
            if (
                session is not None
                and session.session_index == payload.get("session_index")
                and session.step.value == payload.get("step")
                and course.status is CourseStatus.ACTIVE
            ):
                await self._run_step(ctx, now=now)

    async def _checkin_due(
        self, ctx: SessionContext, payload: dict[str, Any], *, now: datetime
    ) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        index = int(payload["session_index"])
        if course.status is CourseStatus.PAUSED:
            # QA edge case: consumed, and the schedule waits for /resume.
            return
        if ctx.session is not None:
            # M7. The open session holds this check-in; closing it schedules
            # the next, so every later date moves back (SE-AC-6).
            self._telemetry.emit(
                Event.CHECKIN_HELD,
                {
                    "course_id": course.id,
                    "session_index": index,
                    "open_session_index": ctx.session.session_index,
                },
            )
            return
        async with self._db.acquire() as conn:
            existing = {s.session_index for s in await learning_sessions(conn, course.id)}
        if index in existing:
            return
        planned_at = datetime.fromisoformat(payload.get("planned_at") or now.isoformat())
        moved = await self._slots.recheck(course, planned_at=planned_at, now=now)
        if moved is not None:
            # Slot-picker S1: the slot became busy, so the check-in moves to
            # the next free fit today and nothing is sent yet.
            self._schedule_checkin(ctx, course, index=index, pick=moved)
            return
        await self._open_session(ctx, index=index, slot_source=payload.get("slot_source"), now=now)

    async def _open_session(
        self, ctx: SessionContext, *, index: int, slot_source: str | None, now: datetime
    ) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        spans, titles, _ = await self._topics(course.id)
        topic = session_topic(index, spans)
        planned = study_day_date(
            course.start_date,
            index,
            study_days=course.estimated_days,
            active_days=course.active_days,
        )
        session = LearningSession(
            id=None,
            course_id=course.id,
            session_index=index,
            topic_position=topic,
            status=LearningStatus.OPEN,
            step=LearningStep.CHECKIN,
            planned_date=planned,
            first_delivered_at=now,
            slot_source=slot_source,
            data={"last_activity_at": now.isoformat()},
        )
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.OPEN_LEARNING_SESSION,
                payload={
                    "course_id": course.id,
                    "session_index": index,
                    "topic_position": topic,
                    "planned_date": planned.isoformat(),
                    "first_delivered_at": now.isoformat(),
                    "slot_source": slot_source,
                    "data": session.data,
                },
            )
        )
        ctx.session = session
        self._arm_nudges(ctx)
        self._say(
            ctx,
            say.checkin(
                index=index,
                total=course.estimated_days,
                topic=titles.get(topic, f"Topic {topic}"),
                minutes=course.minutes_per_day,
            ),
        )
        self._telemetry.emit(
            Event.CHECKIN_SENT,
            {
                "course_id": course.id,
                "session_index": index,
                "planned_date": planned.isoformat(),
                "slot_source": slot_source,
            },
        )

    async def _reminder_due(
        self, ctx: SessionContext, payload: dict[str, Any], *, now: datetime
    ) -> None:
        """A snoozed check-in arrives again (M10)."""
        course, session = ctx.course, ctx.session
        assert course is not None  # noqa: S101  checked by the caller
        if (
            session is None
            or session.session_index != payload.get("session_index")
            or session.step is not LearningStep.CHECKIN
            or course.status is not CourseStatus.ACTIVE
        ):
            return
        _, titles, _ = await self._topics(course.id)
        self._say(
            ctx,
            say.checkin(
                index=session.session_index,
                total=course.estimated_days,
                topic=titles.get(session.topic_position, ""),
                minutes=course.minutes_per_day,
            ),
        )

    # ------------------------------------------------------------- messages

    async def _handle_message(
        self, event: EventRecord, ctx: SessionContext, *, now: datetime
    ) -> None:
        ctx.spoken = bool(event.payload.get("spoken"))
        await self._handle_text(ctx, (event.text or "").strip(), event.created_at or now, now=now)

    async def _handle_text(
        self, ctx: SessionContext, text: str, inbound_at: datetime, *, now: datetime
    ) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        command = parse_command(text)
        if command is not None:
            await self._command(ctx, command[0], command[1], inbound_at=inbound_at, now=now)
            return

        # Session-engine v2 M18. A pending end request is checked before
        # state-first routing, so a "yes" with a question open confirms the
        # ending and is not graded. Anything else cancels it.
        if course.end_requested_at is not None:
            window = timedelta(minutes=self._settings.end_course_confirm_minutes)
            within = now - course.end_requested_at <= window
            self._set_course(ctx, end_requested_at=None)
            if within and is_confirmation(text):
                await self._end_course(ctx, inbound_at=inbound_at, now=now)
                return

        session = ctx.session
        if session is not None:
            self._recap_if_returning(ctx, inbound_at=inbound_at, now=now)
            session.data["last_activity_at"] = now.isoformat()
            self._touch(ctx)

        if course.status is CourseStatus.PAUSED:
            if is_question(text):
                self._queue_freeform(ctx, text, inbound_at=inbound_at)
            else:
                self._reply(ctx, say.PAUSED_CHECKIN, inbound_at)
            return

        if session is None:
            self._free_text(ctx, text, inbound_at=inbound_at, now=now)
            return
        if session.step is LearningStep.CHECKIN:
            if is_ready(text):
                await self._start_session(ctx, inbound_at=inbound_at, now=now)
            elif is_question(text) or is_preference(text):
                self._free_text(ctx, text, inbound_at=inbound_at, now=now)
            else:
                self._reply(ctx, say.NOT_READY, inbound_at)
            return
        if session.step is LearningStep.QUESTION:
            await self._answer(ctx, text, inbound_at=inbound_at, now=now)
            return
        if session.step is LearningStep.GRADING:
            pending = ctx.pending_answer
            if pending is not None and pending["position"] == session.data.get("grading"):
                # SE-AC-13. Texts that arrive in one batch while a question
                # is open are one answer, joined in arrival order.
                pending["texts"].append(text)
                self._save_answer(ctx, pending)
                return
            self._reply(ctx, say.GRADING_IN_PROGRESS, inbound_at)
            return
        # The lesson or questions are being written: a question is answered,
        # anything else waits.
        if is_question(text):
            self._queue_freeform(ctx, text, inbound_at=inbound_at)
        else:
            self._reply(ctx, "One moment, today's session is on its way.", inbound_at)

    def _free_text(
        self, ctx: SessionContext, text: str, *, inbound_at: datetime, now: datetime
    ) -> None:
        if is_preference(text):
            self._record_preference(ctx, text, now=now)
            self._reply(ctx, say.PREFERENCE_NOTED, inbound_at)
        elif is_question(text):
            self._queue_freeform(ctx, text, inbound_at=inbound_at)
        else:
            self._reply(ctx, say.CHATTER, inbound_at)

    def _recap_if_returning(
        self, ctx: SessionContext, *, inbound_at: datetime, now: datetime
    ) -> None:
        """Session-engine S2. A learner back after hours gets a one-line
        recap before the pending step."""
        session = ctx.session
        assert session is not None  # noqa: S101  checked by the caller
        last = session.data.get("last_activity_at")
        if not last or session.step not in {LearningStep.CHECKIN, LearningStep.QUESTION}:
            return
        gap = now - datetime.fromisoformat(last)
        if gap < timedelta(hours=self._settings.session_recap_gap_hours):
            return
        where = (
            "your check-in is waiting"
            if session.step is LearningStep.CHECKIN
            else f"question {session.data.get('current', 1)} is open"
        )
        self._reply(ctx, f"Welcome back. Session {session.session_index}: {where}.", inbound_at)

    async def _start_session(
        self, ctx: SessionContext, *, inbound_at: datetime, now: datetime
    ) -> None:
        course, session = ctx.course, ctx.session
        assert course is not None and session is not None  # noqa: S101  checked by the caller
        session.started_at = now
        if session.missed is None:
            session.missed = missed(session.first_delivered_at, now, self.tz)
        await self._progress(ctx, now=now)
        session.step = LearningStep.LESSON
        session.data["ready_at"] = inbound_at.isoformat()
        self._touch(ctx)
        self._telemetry.emit(
            Event.SESSION_STARTED,
            {
                "course_id": course.id,
                "session_index": session.session_index,
                "start_latency_s": int((now - session.first_delivered_at).total_seconds()),
                "missed": session.missed,
            },
        )
        self._queue_step(ctx)

    # ----------------------------------------------------------------- steps

    async def _step_lesson(self, ctx: SessionContext, *, now: datetime) -> None:
        """M4. Reading-led, or labelled as not from a verified source."""
        course, session = ctx.course, ctx.session
        assert course is not None and session is not None  # noqa: S101  checked by the caller
        spans, titles, subtopics = await self._topics(course.id)
        topic = session.topic_position
        reading = await self._reading(course.id, topic)
        recall = await self._memory.recall(
            course_id=course.id, topic_position=topic, query=titles.get(topic, ""), purpose="lesson"
        )
        part = subtopic_part(session.session_index, topic, spans)
        span_length = (
            topic_last_session(topic, spans, course.estimated_days)
            - next(s.scheduled_day for s in spans if s.position == topic)
            + 1
        )
        today = _subtopics_for(subtopics.get(topic, []), part, span_length)
        draft = await self._gateway.structured(
            TaskSlot.SESSION_LESSON,
            schema=LessonDraft,
            system=prompts.LESSON_SYSTEM,
            prompt=prompts.lesson_prompt(
                concept=course.concept,
                topic=titles.get(topic, ""),
                subtopics=today,
                level=course.level,
                minutes=course.minutes_per_day,
                reading=reading,
                facts=[fact.fact for fact in recall.facts],
            ),
            **self._budget(ctx),
        )
        grounded = bool(reading)
        sources = [(item.get("title") or item["url"], item["url"]) for item in reading]
        self._reply(
            ctx,
            say.lesson(body=draft.lesson, sources=sources, grounded=grounded),
            _instant(session.data.get("ready_at")),
        )
        self._telemetry.emit(
            Event.LESSON_SENT,
            {
                "course_id": course.id,
                "session_index": session.session_index,
                "grounded": grounded,
                "extract_truncated": any(item.get("extract_truncated") for item in reading),
            },
        )
        session.step = LearningStep.QUESTIONS
        session.step_attempts = 0
        session.last_error = None
        self._touch(ctx)
        self._queue_step(ctx)

    async def _step_questions(self, ctx: SessionContext, *, now: datetime) -> None:
        """Quiz-engine M1 to M3. One call writes today's three questions and
        the due reviews, from the stored extracts (QE-AC-1, QE-AC-2)."""
        course, session = ctx.course, ctx.session
        assert course is not None and session is not None  # noqa: S101  checked by the caller
        _, titles, _ = await self._topics(course.id)
        topic = session.topic_position
        today = local_date(now, self.tz)
        async with self._db.acquire() as conn:
            states = await review_states(conn, course.id)
        due, _ = due_reviews(
            states, today, cap=course.review_cap or self._settings.review_cap_per_session
        )
        by_topic = {state.topic_position: state for state in states}
        reviews = [
            {
                "topic_position": position,
                "title": titles.get(position, ""),
                # Quiz-engine M9: a different format from the topic's
                # previous review, alternating between the free-text two.
                "format": _review_format(by_topic[position].last_format),
                "reading": await self._reading(course.id, position),
            }
            for position in due
        ]
        reading = await self._reading(course.id, topic)
        recall = await self._memory.recall(
            course_id=course.id,
            topic_position=topic,
            query=titles.get(topic, ""),
            purpose="questions",
        )
        written = await self._gateway.structured(
            TaskSlot.QUIZ_QUESTIONS,
            schema=QuestionSet,
            system=prompts.QUESTIONS_SYSTEM,
            prompt=prompts.questions_prompt(
                concept=course.concept,
                topic_position=topic,
                topic=titles.get(topic, ""),
                reading=reading,
                reviews=reviews,
                facts=[fact.fact for fact in recall.facts],
            ),
            **self._budget(ctx),
        )
        grounded_topics = {topic} if reading else set()
        grounded_topics |= {r["topic_position"] for r in reviews if r["reading"]}
        questions = _validated(written, topic=topic, reviews=due, grounded=grounded_topics)
        sources = {topic: reading, **{r["topic_position"]: r["reading"] for r in reviews}}
        for question in questions:
            items = sources.get(question["topic_position"]) or []
            # Quiz-engine M4: the item it was written from, or none for a
            # question written from the lesson alone.
            question["source_item_id"] = items[0]["id"] if items else None
        session_id = await self._session_id(session)
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_QUESTIONS,
                payload={"session_id": session_id, "questions": questions},
            )
        )
        session.data["total"] = len(questions)
        session.data["current"] = 1
        session.step = LearningStep.QUESTION
        session.step_attempts = 0
        session.last_error = None
        self._touch(ctx)
        first = questions[0]
        self._say(
            ctx, say.question(_as_question(first, session_id), number=1, total=len(questions))
        )
        self._asked(ctx, session, first)

    def _asked(self, ctx: SessionContext, session: LearningSession, question: dict) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        session.data["asked_at"] = self._clock.now().isoformat()
        self._telemetry.emit(
            Event.QUESTION_ASKED,
            {
                "course_id": course.id,
                "session_index": session.session_index,
                "topic_position": question["topic_position"],
                "format": question["format"],
                "is_review": question.get("is_review", False),
                "grounded": question.get("grounded", False),
            },
        )

    async def _answer(
        self, ctx: SessionContext, text: str, *, inbound_at: datetime, now: datetime
    ) -> None:
        """M5. An answer to the open question. Multiple choice and a
        non-answer are graded here by rule; free text queues grading."""
        course, session = ctx.course, ctx.session
        assert course is not None and session is not None  # noqa: S101  checked by the caller
        position = int(session.data.get("current", 1))
        question = await self._question(session, position)
        if question is None:
            return
        await self._progress(ctx, now=now)
        if ctx.spoken:
            spoken = session.data.setdefault("spoken_questions", [])
            if question.id not in spoken:
                spoken.append(question.id)
        if question.format is QuestionFormat.MULTIPLE_CHOICE:
            choice = normalise_spoken_choice(text) if ctx.spoken else text
            band = grade_choice(choice, question.options or [], question.answer_key)
            if band is None and ctx.spoken:
                # ADR 0021 decision 8: ambiguous speech is low confidence, not
                # a wrong answer, and the one re-ask is kept for typed replies.
                self._touch(ctx)
                self._reply(ctx, say.SPOKEN_CHOICE_UNCLEAR, inbound_at)
                return
            if band is None and session.data.get("reasked") != position:
                # Quiz-engine M5: re-asked once, then graded wrong by rule.
                session.data["reasked"] = position
                self._touch(ctx)
                self._reply(ctx, say.UNREADABLE_CHOICE, inbound_at)
                return
            band = band or GradeBand.WRONG
            self._save_answer(
                ctx,
                {
                    "question_id": question.id,
                    "position": position,
                    "texts": [text],
                    "inbound_at": inbound_at,
                },
            )
            await self._record_grade(
                ctx,
                question,
                band=band,
                feedback_text=question.reference,
                via="rule",
                inbound_at=inbound_at,
                now=now,
            )
            return
        if is_non_answer(text):
            # Quiz-engine S4: graded wrong, no model call.
            self._save_answer(
                ctx,
                {
                    "question_id": question.id,
                    "position": position,
                    "texts": [text or "(no answer)"],
                    "inbound_at": inbound_at,
                },
            )
            await self._record_grade(
                ctx,
                question,
                band=GradeBand.WRONG,
                feedback_text=say.non_answer_feedback(question.reference),
                via="rule",
                inbound_at=inbound_at,
                now=now,
                plain=True,
            )
            return
        pending = {
            "question_id": question.id,
            "position": position,
            "texts": [text],
            "inbound_at": inbound_at,
        }
        ctx.pending_answer = pending
        self._save_answer(ctx, pending)
        session.step = LearningStep.GRADING
        session.data["grading"] = position
        session.data["answer_inbound_at"] = inbound_at.isoformat()
        session.step_attempts = 0
        self._touch(ctx)
        # SE-AC-14. Grading is a continuation queued in the same commit as
        # the stored answer; this run makes no model call.
        self._queue_step(ctx)

    def _save_answer(self, ctx: SessionContext, pending: dict[str, Any]) -> None:
        course, session = ctx.course, ctx.session
        assert course is not None and session is not None  # noqa: S101  checked by the caller
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_ANSWER,
                payload={
                    "question_id": pending["question_id"],
                    "answer": "\n".join(pending["texts"]),
                    "inbound_at": pending["inbound_at"].isoformat(),
                    "messages_joined": len(pending["texts"]),
                },
            )
        )
        if len(pending["texts"]) == 1:
            self._telemetry.emit(
                Event.ANSWER_RECEIVED,
                {
                    "course_id": course.id,
                    "session_index": session.session_index,
                    "messages_joined": 1,
                    "modality": "spoken" if ctx.spoken else "typed",
                },
            )

    async def _step_grading(self, ctx: SessionContext, *, now: datetime) -> None:
        """Quiz-engine M5. The grader's band, never one it did not produce."""
        session = ctx.session
        assert session is not None  # noqa: S101  checked by the caller
        position = int(session.data.get("grading", session.data.get("current", 1)))
        question = await self._question(session, position)
        if question is None:
            return
        async with self._db.acquire() as conn:
            answers = await session_answers(conn, question.session_id)
        answer = answers.get(question.id)
        if answer is None:
            return
        result = await self._gateway.structured(
            TaskSlot.QUIZ_GRADING,
            schema=GradeResult,
            system=prompts.GRADING_SYSTEM,
            prompt=prompts.grading_prompt(
                question=question.prompt,
                rubric=question.rubric,
                model_answer=question.answer_key,
                answer=answer.answer,
            ),
            **self._budget(ctx),
        )
        band = GradeBand(result.band)
        await self._record_grade(
            ctx,
            question,
            band=band,
            feedback_text=result.feedback,
            via="model",
            inbound_at=answer.inbound_at,
            now=now,
            answer_id=answer.id,
            misconception=result.misconception,
            worked=result.worked_explanation,
            latency_s=int((now - answer.inbound_at).total_seconds()),
        )

    async def _record_grade(
        self,
        ctx: SessionContext,
        question: QuizQuestion,
        *,
        band: GradeBand,
        feedback_text: str,
        via: str,
        inbound_at: datetime,
        now: datetime,
        answer_id: int | None = None,
        misconception: str = "",
        worked: str = "",
        latency_s: int = 0,
        plain: bool = False,
    ) -> None:
        course, session = ctx.course, ctx.session
        assert course is not None and session is not None  # noqa: S101  checked by the caller
        score = BAND_SCORES[band]
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_GRADE,
                payload={
                    "question_id": question.id,
                    "band": band.value,
                    "score": str(score),
                    "feedback": feedback_text,
                    "graded_via": via,
                    "grading_attempts": session.step_attempts,
                    "study_day": session.session_index,
                    "study_week": (session.session_index - 1) // max(course.active_days, 1) + 1,
                },
            )
        )
        body = (
            feedback_text
            if plain
            else say.feedback(band=band, text=feedback_text, reference=question.reference)
        )
        self._reply(ctx, body, inbound_at)
        study_week = (session.session_index - 1) // max(course.active_days, 1) + 1
        self._telemetry.emit(
            Event.ANSWER_GRADED,
            {
                "course_id": course.id,
                "session_index": session.session_index,
                "topic_position": question.topic_position,
                "format": question.format.value,
                "is_review": question.is_review,
                "band": band.value,
                "score": float(score),
                "study_week": study_week,
                "via": via,
                "grading_latency_s": latency_s,
                "modality": "spoken"
                if question.id in session.data.get("spoken_questions", [])
                else "typed",
            },
        )
        scores = session.data.setdefault("scores", {})
        scores[str(question.position)] = str(score)

        if misconception.strip() and answer_id is not None:
            self._write_fact(
                ctx,
                kind=FactKind.MISCONCEPTION,
                fact=misconception.strip(),
                topic=question.topic_position,
                answer_id=answer_id,
                now=now,
            )
        if question.is_review:
            await self._update_review(
                ctx, question.topic_position, band, now=now, review_format=question.format.value
            )
        await self._advance(ctx, now=now)

    async def _advance(self, ctx: SessionContext, *, now: datetime) -> None:
        session = ctx.session
        assert session is not None  # noqa: S101  checked by the caller
        total = int(session.data.get("total", 0))
        position = int(session.data.get("grading", session.data.get("current", 1)))
        session.data.pop("grading", None)
        session.step_attempts = 0
        session.last_error = None
        if position >= total:
            await self._close_session(ctx, status=LearningStatus.COMPLETED, now=now)
            return
        nxt = position + 1
        question = await self._question(session, nxt)
        session.data["current"] = nxt
        session.step = LearningStep.QUESTION
        self._touch(ctx)
        if question is not None:
            ctx.outcome.writes.append(
                DomainWrite(op=DomainOp.MARK_QUESTION_ASKED, payload={"question_id": question.id})
            )
            self._say(ctx, say.question(question, number=nxt, total=total))
            self._asked(
                ctx,
                session,
                {
                    "topic_position": question.topic_position,
                    "format": question.format.value,
                    "is_review": question.is_review,
                    "grounded": question.grounded,
                },
            )

    async def _update_review(
        self,
        ctx: SessionContext,
        topic: int,
        band: GradeBand,
        *,
        now: datetime,
        review_format: str | None = None,
    ) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        async with self._db.acquire() as conn:
            states = {state.topic_position: state for state in await review_states(conn, course.id)}
            missed_before = await last_miss_feedback(conn, course.id, topic)
        current = states.get(topic)
        if (
            band is GradeBand.CORRECT
            and current is not None
            and current.last_band in {GradeBand.WRONG, GradeBand.PARTIAL}
            and missed_before
        ):
            # Memory-layer M6. A topic reviewed correct after an earlier miss:
            # the earlier feedback's explanation is one that worked.
            self._write_fact(
                ctx,
                kind=FactKind.WORKED_EXPLANATION,
                fact=missed_before[:300],
                topic=topic,
                answer_id=None,
                now=now,
            )
        box = next_box(current.box if current else 1, band)
        today = local_date(now, self.tz)
        intervals = self._settings.review_intervals_days
        due = review_due(today, box, intervals)
        self._save_review(ctx, topic, min(box, len(intervals)), due, band, review_format)

    def _save_review(
        self,
        ctx: SessionContext,
        topic: int,
        box: int,
        due,
        band: GradeBand | None,
        review_format: str | None = None,
    ) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_REVIEW_STATE,
                payload={
                    "course_id": course.id,
                    "topic_position": topic,
                    "box": box,
                    "due_date": due.isoformat() if due else None,
                    "last_band": band.value if band else None,
                    "last_format": review_format,
                },
            )
        )
        self._telemetry.emit(
            Event.REVIEW_SCHEDULED,
            {
                "course_id": course.id,
                "topic_position": topic,
                "box": box,
                "interval_days": (
                    self._settings.review_intervals_days[box - 1] if due is not None else None
                ),
            },
        )

    async def _step_freeform(
        self, ctx: SessionContext, payload: dict[str, Any], *, now: datetime
    ) -> None:
        """M12. Answered from the stored reading; a question changes nothing
        about the session (SE-AC-17)."""
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        topic = int(payload.get("topic_position") or 1)
        _, titles, _ = await self._topics(course.id)
        reading = await self._reading(course.id, topic)
        try:
            result = await self._gateway.structured(
                TaskSlot.FREEFORM_ANSWER,
                schema=FreeformAnswer,
                system=prompts.FREEFORM_SYSTEM,
                prompt=prompts.freeform_prompt(
                    topic=titles.get(topic, ""), question=payload["question"], reading=reading
                ),
                **self._budget(ctx),
            )
        except SpendCeilingError as exc:
            await self._pause_for_spend(ctx, exc, now=now)
            return
        except (ModelError, TimeoutError):
            self._reply(
                ctx,
                "I could not answer that just now. Ask again in a little while.",
                _instant(payload.get("inbound_at")),
            )
            return
        grounded = bool(reading) and result.grounded
        self._reply(
            ctx,
            say.freeform(answer=result.answer, grounded=grounded),
            _instant(payload.get("inbound_at")),
        )
        self._telemetry.emit(
            Event.FREEFORM_QUESTION_ANSWERED, {"course_id": course.id, "grounded": grounded}
        )

    # --------------------------------------------------------------- closing

    async def _close_session(
        self, ctx: SessionContext, *, status: LearningStatus, now: datetime, at_step: str = ""
    ) -> None:
        """M7, M8 and M11. Close, record, and schedule the next study day."""
        course, session = ctx.course, ctx.session
        assert course is not None and session is not None  # noqa: S101  checked by the caller
        if status is LearningStatus.SKIPPED:
            await self._end_stall(ctx, "progress", now=now)
        session.status = status
        session.step = LearningStep.CLOSED
        session.closed_at = now
        if session.missed is None:
            session.missed = missed(session.first_delivered_at, now, self.tz)
        self._touch(ctx)
        ctx.outcome.writes.append(nudges.disarm(course.id))
        spans, titles, _ = await self._topics(course.id)
        scores = [Decimal(v) for v in (session.data.get("scores") or {}).values()]
        total_score = sum(scores, Decimal(0))
        asked = int(session.data.get("total", 0))

        if status is LearningStatus.COMPLETED:
            last = topic_last_session(session.topic_position, spans, course.estimated_days)
            if session.session_index >= last:
                # ADR 0006 parameter 30. The topic enters review when its
                # last session completes, never while it is still taught.
                async with self._db.acquire() as conn:
                    known = {s.topic_position for s in await review_states(conn, course.id)}
                if session.topic_position not in known:
                    due = review_due(
                        local_date(now, self.tz), 1, self._settings.review_intervals_days
                    )
                    self._save_review(ctx, session.topic_position, 1, due, None)

        self._write_entry(
            ctx,
            key=str(session.session_index),
            body=_session_entry(session, titles, status, total_score, asked, self.tz),
        )
        verdict = f"{total_score:g} of {asked}" if status is LearningStatus.COMPLETED else "skipped"
        self._report(
            ctx,
            f"session-{session.session_index}",
            f"Session {session.session_index} closed: {verdict}.",
            now=now,
        )

        closed = await self._closed_count(course.id) + 1
        if status is LearningStatus.COMPLETED:
            self._telemetry.emit(
                Event.SESSION_COMPLETED,
                {
                    "course_id": course.id,
                    "session_index": session.session_index,
                    "planned_date": session.planned_date.isoformat(),
                    "completed_date": local_date(now, self.tz).isoformat(),
                    "slip_days": slip_days(session.planned_date, local_date(now, self.tz)),
                    "questions_answered": len(scores),
                    "reviews_answered": sum(
                        1 for p in (session.data.get("scores") or {}) if int(p) > 3
                    ),
                    "missed": session.missed,
                },
            )
        else:
            self._telemetry.emit(
                Event.SESSION_SKIPPED,
                {
                    "course_id": course.id,
                    "session_index": session.session_index,
                    "planned_date": session.planned_date.isoformat(),
                    "at_step": at_step,
                    "missed": session.missed,
                },
            )

        if closed >= course.estimated_days:
            await self._complete_course(ctx, now=now)
            return
        pick = await self._slots.next_checkin(course, now=now, purpose="next")
        self._schedule_checkin(ctx, course, index=session.session_index + 1, pick=pick)
        self._handle_reconnect(ctx, pick, now=now)
        projected = projected_end(
            approved_end=course.estimated_end_date,
            today=pick.at.astimezone(self.tz).date() - timedelta(days=1),
            remaining_sessions=course.estimated_days - closed,
            active_days=course.active_days,
        )
        if status is LearningStatus.COMPLETED:
            self._say(
                ctx,
                say.session_closed(
                    index=session.session_index,
                    total=course.estimated_days,
                    score=total_score,
                    asked=asked,
                    next_at=pick.at.astimezone(self.tz),
                    projected=projected,
                    approved=course.estimated_end_date,
                ),
            )
        else:
            self._say(ctx, say.skipped(pick.at.astimezone(self.tz)))

    async def _complete_course(self, ctx: SessionContext, *, now: datetime) -> None:
        """M14 and SE-AC-18. Once, with completed against planned."""
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        sessions = await self._sessions_with_current(ctx)
        completed = [s for s in sessions if s.status is LearningStatus.COMPLETED]
        skipped = [s for s in sessions if s.status is LearningStatus.SKIPPED]
        async with self._db.acquire() as conn:
            graded = await course_scores(conn, course.id)
        session_scores = (
            [Decimal(v) for v in (ctx.session.data.get("scores") or {}).values()]
            if ctx.session
            else []
        )
        all_scores = [row["score"] for row in graded] + session_scores
        average = (sum(all_scores, Decimal(0)) / len(all_scores)) if all_scores else None
        effective_end = course.estimated_end_date + timedelta(seconds=course.spend_paused_seconds)
        by_end = sum(
            1
            for s in completed
            if s.closed_at and local_date(s.closed_at, self.tz) <= effective_end
        )
        self._set_course(ctx, status=CourseStatus.COMPLETED.value, ended_at=now)
        await self._wind_down(ctx, reason="completed")
        async with self._db.acquire() as conn:
            replans = sum(
                1 for p in await course_proposals(conn, course.id) if p["status"] == "approved"
            )
        self._write_entry(
            ctx,
            key="closing",
            body=f"### Course completed {local_date(now, self.tz).isoformat()}\n\n"
            f"- Sessions completed: {len(completed)} of {course.estimated_days}\n"
            f"- Skipped: {len(skipped)}",
            kind="course",
        )
        self._report(
            ctx,
            "closing",
            f"Course closed: {len(completed)} of {course.estimated_days} sessions completed.",
            now=now,
        )
        self._say(
            ctx,
            say.course_completed(
                concept=course.concept,
                completed=len(completed),
                planned=course.estimated_days,
                average=average,
                standings=await self._standings(ctx.course.id, ctx.session),
            ),
        )
        self._telemetry.emit(
            Event.COURSE_COMPLETED,
            {
                "course_id": course.id,
                "planned_sessions": course.estimated_days,
                "completed_by_end_date": by_end,
                "completed_eventually": len(completed),
                "skipped": len(skipped),
                "effective_end_date": effective_end.isoformat(),
                "approved_end_date": course.estimated_end_date.isoformat(),
                # ADR 0019 decision 9. The first approval's figures, kept
                # through every re-plan.
                "first_end_date": (course.first_end_date or course.estimated_end_date).isoformat(),
                "first_planned_sessions": course.first_estimated_days or course.estimated_days,
                "replans_applied": replans,
            },
        )

    async def _standings(self, course_id: int, current: LearningSession | None) -> list[str]:
        """M14. Each topic's average score, and whether it is still in review."""
        _, titles, _ = await self._topics(course_id)
        async with self._db.acquire() as conn:
            graded = await course_scores(conn, course_id)
            states = {s.topic_position: s for s in await review_states(conn, course_id)}
        scores: dict[int, list[Decimal]] = {}
        for row in graded:
            scores.setdefault(row["topic_position"], []).append(row["score"])
        if current is not None:
            # The closing session's grades commit with this run, after the
            # query above, so they are added from the session record.
            for value in (current.data.get("scores") or {}).values():
                scores.setdefault(current.topic_position, []).append(Decimal(value))
        lines = []
        for position, title in sorted(titles.items()):
            values = scores.get(position)
            average = f"{sum(values, Decimal(0)) / len(values):.0%}" if values else "no answers"
            state = states.get(position)
            review = "" if state is None or state.due_date is None else f", review box {state.box}"
            lines.append(f"{position}. {title}: {average}{review}")
        return lines

    async def _end_course(
        self, ctx: SessionContext, *, inbound_at: datetime, now: datetime
    ) -> None:
        """Session-engine v2 M18 and SE-AC-26. One commit: the course and any
        open session abandoned, the course's session timers cancelled, due
        reviews dropped by the course ending, learner facts kept."""
        course, session = ctx.course, ctx.session
        assert course is not None  # noqa: S101  checked by the caller
        session_open = session is not None
        await self._end_stall(ctx, "ended", now=now)
        await self._wind_down(ctx, reason="abandoned")
        if session is not None:
            session.status = LearningStatus.ABANDONED
            session.step = LearningStep.CLOSED
            session.closed_at = now
            if session.missed is None and session.started_at is None:
                session.missed = missed(session.first_delivered_at, now, self.tz)
            self._touch(ctx)
        sessions = await self._sessions_with_current(ctx)
        completed = sum(1 for s in sessions if s.status is LearningStatus.COMPLETED)
        skipped = sum(1 for s in sessions if s.status is LearningStatus.SKIPPED)
        self._write_entry(
            ctx,
            key="closing",
            body=f"### Course ended {local_date(now, self.tz).isoformat()}\n\n"
            f"- Ended early with /endcourse\n"
            f"- Sessions completed: {completed} of {course.estimated_days}",
            kind="course",
        )
        self._report(
            ctx,
            "closing",
            f"Course ended early: {completed} of {course.estimated_days} sessions completed.",
            now=now,
        )
        self._set_course(
            ctx, status=CourseStatus.ABANDONED.value, ended_at=now, end_requested_at=None
        )
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.CANCEL_TIMERS,
                payload={"course_id": course.id, "kind": SESSION_TIMER_KIND},
            )
        )
        self._reply(
            ctx,
            say.course_ended(
                concept=course.concept, completed=completed, planned=course.estimated_days
            ),
            inbound_at,
        )
        self._telemetry.emit(
            Event.COURSE_ABANDONED,
            {
                "course_id": course.id,
                "planned_sessions": course.estimated_days,
                "completed": completed,
                "skipped": skipped,
                "last_session_index": max((s.session_index for s in sessions), default=0),
                "session_open": session_open,
                "first_planned_sessions": course.first_estimated_days or course.estimated_days,
            },
        )

    # --------------------------------------------------------------- commands

    async def _command(
        self,
        ctx: SessionContext,
        command: Command,
        argument: str,
        *,
        inbound_at: datetime,
        now: datetime,
    ) -> None:
        course, session = ctx.course, ctx.session
        assert course is not None  # noqa: S101  checked by the caller
        if course.end_requested_at is not None and command is not Command.END_COURSE:
            self._set_course(ctx, end_requested_at=None)
        state = (
            "paused"
            if course.status is CourseStatus.PAUSED
            else "question_open"
            if session is not None and session.step is LearningStep.QUESTION
            else "checkin_pending"
            if session is not None and session.step is LearningStep.CHECKIN
            else "idle"
        )
        self._telemetry.emit(Event.COMMAND_RECEIVED, {"command": command.value, "state": state})

        if command is Command.STATUS:
            await self._status(ctx, inbound_at=inbound_at, now=now)
        elif command is Command.PAUSE:
            await self._pause(ctx, inbound_at=inbound_at, now=now)
        elif command is Command.RESUME:
            await self._resume(ctx, inbound_at=inbound_at, now=now)
        elif command is Command.LATER:
            await self._later(ctx, inbound_at=inbound_at, now=now)
        elif command is Command.SKIP:
            if session is None:
                self._reply(ctx, say.NOTHING_TO_SKIP, inbound_at)
            else:
                at_step = session.step.value
                await self._close_session(
                    ctx, status=LearningStatus.SKIPPED, now=now, at_step=at_step
                )
        elif command is Command.END_COURSE:
            completed = await self._closed_count(course.id, status=LearningStatus.COMPLETED)
            # ADR 0017 decision 3: one pending request per course. The newest
            # stands, so an end request clears a verifier's.
            self._set_course(ctx, end_requested_at=now, pending_request=None)
            self._reply(
                ctx,
                say.end_confirm(
                    concept=course.concept,
                    completed=completed,
                    planned=course.estimated_days,
                    minutes=self._settings.end_course_confirm_minutes,
                ),
                inbound_at,
            )
        elif command is Command.MEMORY:
            async with self._db.acquire() as conn:
                facts = await all_facts(conn)
            self._reply(
                ctx,
                say.memory_list([(f.id, f.kind.value, f.fact) for f in facts]),
                inbound_at,
            )
        elif command is Command.FORGET:
            await self._forget(ctx, argument, inbound_at=inbound_at, now=now)
        elif command is Command.DISPUTE:
            async with self._db.acquire() as conn:
                graded = await latest_graded_answer(conn, course.id)
            if graded is None:
                self._reply(ctx, say.NOTHING_TO_DISPUTE, inbound_at)
            else:
                ctx.outcome.writes.append(
                    DomainWrite(op=DomainOp.DISPUTE_GRADE, payload={"answer_id": graded["id"]})
                )
                self._telemetry.emit(
                    Event.GRADE_DISPUTED,
                    {"course_id": course.id, "format": graded["format"], "band": graded["band"]},
                )
                self._reply(ctx, say.disputed(), inbound_at)
        elif command is Command.SETUP:
            self._reply(ctx, say.one_course_at_a_time(course.concept), inbound_at)
        else:
            self._reply(ctx, say.COMMANDS, inbound_at)

    async def _status(self, ctx: SessionContext, *, inbound_at: datetime, now: datetime) -> None:
        """Session-engine S1 and SE-AC-24."""
        course, session = ctx.course, ctx.session
        assert course is not None  # noqa: S101  checked by the caller
        closed = await self._closed_count(course.id)
        async with self._db.acquire() as conn:
            pending = await next_session_timer(conn, course.id)
        open_text = None
        if session is not None:
            open_text = f"session {session.session_index}, {session.step.value.replace('_', ' ')}"
        projected = projected_end(
            approved_end=course.estimated_end_date,
            today=local_date(now, self.tz),
            remaining_sessions=course.estimated_days - closed,
            active_days=course.active_days,
        )
        text = say.status(
            concept=course.concept,
            study_day=session.session_index if session else min(closed + 1, course.estimated_days),
            total=course.estimated_days,
            open_session=open_text,
            next_at=pending["due_at"].astimezone(self.tz) if pending else None,
            projected=projected,
            approved=course.estimated_end_date,
            paused=course.status is CourseStatus.PAUSED,
        )
        extra = await self._accountability_status(ctx, now=now)
        self._reply(ctx, text + ("\n\n" + "\n".join(extra) if extra else ""), inbound_at)

    async def _accountability_status(self, ctx: SessionContext, *, now: datetime) -> list[str]:
        """Nudge-policy S1 and weekly-replan S1: the next reminder and when a
        pause would follow, a pending plan change, the next weekly summary,
        and how much the end date can still move."""
        course, session = ctx.course, ctx.session
        assert course is not None  # noqa: S101  checked by the caller
        lines: list[str] = []
        async with self._db.acquire() as conn:
            nudge = await next_nudge_timer(conn, course.id)
            pending = await pending_proposal(conn, course.id)
        if nudge is not None and course.status is CourseStatus.ACTIVE:
            if nudge["payload"].get("purpose") == "pause":
                lines.append(
                    f"With no progress, the course pauses on {self._when(nudge['due_at'])}."
                )
            else:
                lines.append(f"Next reminder: {self._when(nudge['due_at'])}.")
                if session is not None and session.step in _WAITING:
                    policy = get_policy(self._settings.nudge_policy_id)
                    pause = policy.pause_at(anchor_at=session.anchor_at, tz=self.tz)
                    lines.append(f"With no progress, the course pauses on {self._when(pause)}.")
        if pending is not None:
            lines.append("A suggested plan change is waiting. Reply /approve to apply it.")
        if course.next_weekly_at is not None and course.status is CourseStatus.ACTIVE:
            lines.append(f"Next weekly summary: {self._when(course.next_weekly_at)}.")
        if course.first_end_date is not None:
            cap = course.first_end_date + timedelta(days=self._settings.replan_max_total_shift_days)
            left = max((cap - course.estimated_end_date).days, 0)
            lines.append(f"A re-plan can still move the end date by up to {left} days.")
        return lines

    async def _pause(self, ctx: SessionContext, *, inbound_at: datetime, now: datetime) -> None:
        """M9 and SE-AC-7. Check-ins stop; an open session stays open."""
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        if course.status is CourseStatus.PAUSED:
            self._reply(ctx, say.ALREADY_PAUSED, inbound_at)
            return
        self._set_course(
            ctx,
            status=CourseStatus.PAUSED.value,
            paused_at=now,
            paused_reason=PauseReason.LEARNER.value,
        )
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.CANCEL_TIMERS,
                payload={"course_id": course.id, "kind": SESSION_TIMER_KIND},
            )
        )
        await self._end_stall(ctx, "learner_pause", now=now)
        await self._wind_down(ctx, reason="paused")
        self._telemetry.emit(
            Event.COURSE_PAUSED_BY_LEARNER,
            {"course_id": course.id, "session_open": ctx.session is not None},
        )
        self._report(ctx, f"pause-{now:%Y%m%dT%H%M%S}", "Paused by the learner.", now=now)
        self._reply(ctx, say.paused(), inbound_at)

    async def _resume(self, ctx: SessionContext, *, inbound_at: datetime, now: datetime) -> None:
        """M9, and ADR 0012: a spend pause raises the run ceiling."""
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        if course.status is not CourseStatus.PAUSED:
            self._reply(ctx, say.NOT_PAUSED, inbound_at)
            return
        paused_s = int((now - course.paused_at).total_seconds()) if course.paused_at else 0
        reason = course.paused_reason or PauseReason.LEARNER.value
        changes: dict[str, Any] = {
            "status": CourseStatus.ACTIVE.value,
            "paused_at": None,
            "paused_reason": None,
        }
        ceiling = None
        if reason == PauseReason.SPEND.value and course.run_scope:
            spent = await self._gateway.spend(course.run_scope)
            ceiling = spent + self._settings.course_run_ceiling_usd
            changes["run_ceiling_usd"] = str(ceiling)
            changes["spend_paused_seconds"] = course.spend_paused_seconds + paused_s
        self._set_course(ctx, **changes)
        self._telemetry.emit(
            Event.COURSE_RESUMED,
            {"course_id": course.id, "paused_s": paused_s, "pause_reason": reason},
        )
        session = ctx.session
        next_at = None
        # ADR 0019 decision 2: every resume moves the weekly clock, and a
        # resume from a missed pause brings a re-plan proposal.
        self._signal_replan(ctx, purpose="resumed", reason=reason, paused_s=paused_s)
        if session is not None and session.step in _WAITING and reason == PauseReason.MISSED.value:
            # ADR 0018 decision 9. The waiting step comes back at the next
            # slot, and that delivery anchors a fresh cadence.
            pick = await self._slots.later_today(course, now=now) or await self._slots.next_checkin(
                course, now=now, purpose="resume"
            )
            ctx.outcome.timers.append(
                TimerRequest(
                    kind=SESSION_TIMER_KIND,
                    due_at=pick.at,
                    payload={
                        "course_id": course.id,
                        "purpose": "resend",
                        "session_index": session.session_index,
                    },
                )
            )
            next_at = pick.at.astimezone(self.tz)
        elif session is not None and session.step in _WAITING:
            # NP-AC-9: a resume starts a fresh cadence from now.
            session.data["nudge_anchor_at"] = now.isoformat()
            self._touch(ctx)
            self._arm_nudges(ctx)
        if session is not None and session.step in _GENERATING:
            session.step_attempts = 0
            self._touch(ctx)
            self._queue_step(ctx)
        elif session is None:
            course = ctx.course
            assert course is not None  # noqa: S101  narrowed above
            async with self._db.acquire() as conn:
                pending = await next_session_timer(conn, course.id)
            if pending is None:
                pick = await self._slots.next_checkin(course, now=now, purpose="resume")
                index = await self._closed_count(course.id) + 1
                async with self._db.acquire() as conn:
                    existing = await learning_sessions(conn, course.id)
                index = max((s.session_index for s in existing), default=0) + 1
                self._schedule_checkin(ctx, course, index=index, pick=pick)
                self._handle_reconnect(ctx, pick, now=now)
                next_at = pick.at.astimezone(self.tz)
            else:
                next_at = pending["due_at"].astimezone(self.tz)
        self._report(
            ctx, f"resume-{now:%Y%m%dT%H%M%S}", f"Resumed after a {reason} pause.", now=now
        )
        self._reply(ctx, say.resumed(next_at, ceiling=ceiling), inbound_at)

    async def _later(self, ctx: SessionContext, *, inbound_at: datetime, now: datetime) -> None:
        """M10 and SE-AC-8. Moves a pending check-in; marks nothing."""
        course, session = ctx.course, ctx.session
        assert course is not None  # noqa: S101  checked by the caller
        if session is None or session.step is not LearningStep.CHECKIN:
            self._reply(ctx, say.NOTHING_TO_SNOOZE, inbound_at)
            return
        pick = await self._slots.later_today(course, now=now)
        moved_to = "today"
        if pick is None:
            pick = await self._slots.next_checkin(course, now=now, purpose="snooze")
            moved_to = "next_study_day"
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.CANCEL_TIMERS,
                payload={"course_id": course.id, "kind": SESSION_TIMER_KIND},
            )
        )
        ctx.outcome.timers.append(
            TimerRequest(
                kind=SESSION_TIMER_KIND,
                due_at=pick.at,
                payload={
                    "course_id": course.id,
                    "purpose": "reminder",
                    "session_index": session.session_index,
                },
            )
        )
        self._telemetry.emit(
            Event.CHECKIN_SNOOZED,
            {"course_id": course.id, "session_index": session.session_index, "moved_to": moved_to},
        )
        self._reply(ctx, say.snoozed(pick.at.astimezone(self.tz)), inbound_at)

    async def _forget(
        self, ctx: SessionContext, argument: str, *, inbound_at: datetime, now: datetime
    ) -> None:
        """Memory-layer S2 and ML-AC-11. Gone from the record now, and from
        mem0 on the next drain, retried until it succeeds."""
        async with self._db.acquire() as conn:
            facts = {f.id: f for f in await all_facts(conn)}
        try:
            fact_id = int(argument.strip().lstrip("#"))
        except ValueError:
            fact_id = -1
        fact = facts.get(fact_id)
        if fact is None:
            self._reply(ctx, say.forgot(False), inbound_at)
            return
        ctx.outcome.writes.append(
            DomainWrite(op=DomainOp.FORGET_FACT, payload={"fact_id": fact_id})
        )
        self._telemetry.emit(Event.FACT_FORGOTTEN, {"kind": fact.kind.value, "mem0_deleted": False})
        self._arm_drain(ctx, now=now)
        self._reply(ctx, say.forgot(True), inbound_at)

    # ------------------------------------------------------------- memory

    def _record_preference(self, ctx: SessionContext, text: str, *, now: datetime) -> None:
        self._write_fact(
            ctx, kind=FactKind.PREFERENCE, fact=text[:300], topic=None, answer_id=None, now=now
        )

    def _write_fact(
        self,
        ctx: SessionContext,
        *,
        kind: FactKind,
        fact: str,
        topic: int | None,
        answer_id: int | None,
        now: datetime,
    ) -> None:
        """ADR 0013 decision 1. The record first, in this commit; mem0 later."""
        course = ctx.course
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_FACT,
                payload={
                    "course_id": course.id if course else None,
                    "topic_position": topic,
                    "kind": kind.value,
                    "fact": redact_secrets(fact),
                    "source_answer_id": answer_id,
                },
            )
        )
        self._telemetry.emit(
            Event.FACT_WRITTEN,
            {
                "course_id": course.id if course else None,
                "kind": kind.value,
                "topic_position": topic,
            },
        )
        self._arm_drain(ctx, now=now)

    def _arm_drain(self, ctx: SessionContext, *, now: datetime) -> None:
        if ctx.drain_armed:
            return
        ctx.drain_armed = True
        ctx.outcome.timers.append(
            TimerRequest(
                kind=SESSION_TIMER_KIND,
                due_at=now + timedelta(seconds=2),
                payload={"purpose": "memory_sync"},
            )
        )

    async def _drain_memory(self, ctx: SessionContext, *, now: datetime) -> None:
        writes, again = await self._memory.sync_due(now=now)
        ctx.outcome.writes.extend(writes)
        if again:
            ctx.drain_armed = True
            ctx.outcome.timers.append(
                TimerRequest(
                    kind=SESSION_TIMER_KIND,
                    due_at=now + timedelta(seconds=self._settings.memory_sync_retry_schedule[0]),
                    payload={"purpose": "memory_sync"},
                )
            )

    # -------------------------------------------------------- failure paths

    async def _pause_for_spend(
        self, ctx: SessionContext, exc: SpendCeilingError, *, now: datetime
    ) -> None:
        """ADR 0012. A run budget breach pauses the course for an explicit
        resume; the open step stays where it is (SE-AC-15)."""
        course, session = ctx.course, ctx.session
        assert course is not None  # noqa: S101  checked by the caller
        self._set_course(
            ctx,
            status=CourseStatus.PAUSED.value,
            paused_at=now,
            paused_reason=PauseReason.SPEND.value,
        )
        await self._end_stall(ctx, "spend_pause", now=now)
        await self._wind_down(ctx, reason="paused")
        self._telemetry.emit(
            Event.COURSE_PAUSED_FOR_BUDGET,
            {
                "course_id": course.id,
                "step": session.step.value if session else "freeform",
                "budget": "run",
            },
        )
        self._say(ctx, say.paused_for_spend(spend=exc.spend_usd, ceiling=exc.ceiling_usd))

    def _step_failed(self, ctx: SessionContext, exc: Exception, *, now: datetime) -> None:
        """QE-AC-6 and QE-AC-7. Retried on a timer; no step is skipped and no
        answer is lost. Grading retries until it succeeds, telling the
        learner once that feedback is delayed."""
        course, session = ctx.course, ctx.session
        assert course is not None and session is not None  # noqa: S101  checked by the caller
        session.step_attempts += 1
        session.last_error = f"{type(exc).__name__}: {exc}"[:500]
        self._touch(ctx)
        error_class = type(exc).__name__
        log.warning(
            "session step failed",
            extra={
                "session_step": session.step.value,
                "attempt": session.step_attempts,
                "error_class": error_class,
            },
        )
        if session.step is LearningStep.GRADING:
            self._telemetry.emit(
                Event.GRADING_DELAYED,
                {
                    "course_id": course.id,
                    "format": "free_text",
                    "attempt": session.step_attempts,
                    "error_class": error_class,
                },
            )
            if not session.data.get("delay_notified"):
                session.data["delay_notified"] = True
                self._reply(
                    ctx, say.GRADING_DELAYED, _instant(session.data.get("answer_inbound_at"))
                )
        elif session.step_attempts == 1:
            self._say(ctx, "Today's session is delayed a little. I will carry on shortly.")
        delay = backoff_delay(
            session.step_attempts, self._settings.outbox_backoff_schedule, jitter=False
        )
        ctx.outcome.timers.append(
            TimerRequest(
                kind=SESSION_TIMER_KIND,
                due_at=now + timedelta(seconds=delay),
                payload={
                    "course_id": course.id,
                    "purpose": "step_retry",
                    "session_index": session.session_index,
                    "step": session.step.value,
                },
            )
        )

    # ------------------------------------------------------------ Phase 4

    def _arm_nudges(self, ctx: SessionContext) -> None:
        """ADR 0018 decision 3, the only nudge code here: cancel the course's
        nudge timers and set nudge 1 of a fresh stall, in this commit."""
        session = ctx.session
        assert session is not None  # noqa: S101  checked by the caller
        cancel, timer = nudges.arm(session, settings=self._settings)
        ctx.outcome.writes.append(cancel)
        ctx.outcome.timers.append(timer)

    async def _progress(self, ctx: SessionContext, *, now: datetime) -> None:
        """ADR 0018 decision 2. Leaving the first step, an answer or a skip is
        progress: it ends any stall and starts a fresh cadence."""
        session = ctx.session
        assert session is not None  # noqa: S101  checked by the caller
        await self._end_stall(ctx, "progress", now=now)
        session.last_progress_at = now
        self._touch(ctx)
        self._arm_nudges(ctx)

    async def _end_stall(self, ctx: SessionContext, outcome: str, *, now: datetime) -> None:
        """``stall_ended`` for a stall that reached a nudge (the nudge-policy
        tracking plan's north star). A stall with no nudge row is not one."""
        course, session = ctx.course, ctx.session
        if course is None or session is None:
            return
        anchor = session.anchor_at
        async with self._db.acquire() as conn:
            rows = await stall_nudges(
                conn, course.id, session.session_index, nudges.stall_key(anchor)
            )
        if not rows:
            return
        sent = [row for row in rows if row["sent_at"] is not None]
        self._telemetry.emit(
            Event.STALL_ENDED,
            {
                "course_id": course.id,
                "session_index": session.session_index,
                "stall_id": nudges.stall_key(anchor),
                "policy_id": rows[0]["policy_id"],
                "outcome": outcome,
                "nudges_sent": len(sent),
                "last_level": max((row["level"] for row in sent), default=0),
                "hours_to_outcome": round((now - anchor).total_seconds() / 3600, 1),
            },
        )

    async def _wind_down(self, ctx: SessionContext, *, reason: str) -> None:
        """Pause, completion or ending: no nudge or weekly timer survives, and
        a pending re-plan proposal lapses (weekly-replan M7)."""
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        async with self._db.acquire() as conn:
            pending = await pending_proposal(conn, course.id)
        self._wind_down_writes(ctx, reason=reason)
        if pending is not None:
            self._telemetry.emit(
                Event.REPLAN_LAPSED,
                {"course_id": course.id, "proposal_id": pending["id"], "reason": reason},
            )

    def _wind_down_writes(self, ctx: SessionContext, *, reason: str) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        for kind in (nudges.NUDGE_TIMER_KIND, REPLAN_TIMER_KIND):
            ctx.outcome.writes.append(
                DomainWrite(
                    op=DomainOp.CANCEL_TIMERS, payload={"course_id": course.id, "kind": kind}
                )
            )
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.LAPSE_REPLAN_PROPOSALS,
                payload={"course_id": course.id, "reason": reason},
            )
        )

    def _signal_replan(self, ctx: SessionContext, *, purpose: str, **extra: Any) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.ENQUEUE_CONTINUATION,
                payload={
                    "chat_id": course.chat_id,
                    "correlation_id": ctx.correlation_id,
                    "payload": {
                        "owner": str(ContinuationOwner.REPLAN),
                        "purpose": purpose,
                        "course_id": course.id,
                        **extra,
                    },
                },
            )
        )

    async def _resend_due(
        self, ctx: SessionContext, payload: dict[str, Any], *, now: datetime
    ) -> None:
        """ADR 0018 decision 9. After a missed pause, the waiting step again:
        the check-in, or the open question after a one-line recap."""
        course, session = ctx.course, ctx.session
        assert course is not None  # noqa: S101  checked by the caller
        if (
            session is None
            or session.session_index != payload.get("session_index")
            or session.step not in _WAITING
            or course.status is not CourseStatus.ACTIVE
        ):
            return
        if session.step is LearningStep.CHECKIN:
            _, titles, _ = await self._topics(course.id)
            self._say(
                ctx,
                say.checkin(
                    index=session.session_index,
                    total=course.estimated_days,
                    topic=titles.get(session.topic_position, ""),
                    minutes=course.minutes_per_day,
                ),
            )
        else:
            position = int(session.data.get("current", 1))
            question = await self._question(session, position)
            self._say(
                ctx,
                f"Welcome back. Session {session.session_index}: question {position} is open.",
            )
            if question is not None:
                total = int(session.data.get("total", position))
                self._say(ctx, say.question(question, number=position, total=total))
        session.data["nudge_anchor_at"] = now.isoformat()
        self._touch(ctx)
        self._arm_nudges(ctx)

    # --------------------------------------------------------------- helpers

    def _budget(self, ctx: SessionContext) -> dict[str, Any]:
        """ADR 0012 and SE-AC-15. Every Phase 3 call spends on the course's
        run budget, and every one has a deadline (SE-AC-14)."""
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        return {
            "budget_scope": course.run_scope or f"run-course-{course.id}",
            "ceiling": (
                course.run_ceiling_usd
                if course.run_ceiling_usd is not None
                else self._settings.course_run_ceiling_usd
            ),
            "run_id": ctx.run_id,
            "correlation_id": ctx.correlation_id,
            "deadline": ctx.deadline,
        }

    def _queue_step(self, ctx: SessionContext) -> None:
        course, session = ctx.course, ctx.session
        assert course is not None and session is not None  # noqa: S101  checked by the caller
        if ctx.continuation_queued:
            return
        ctx.continuation_queued = True
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.ENQUEUE_CONTINUATION,
                payload={
                    "chat_id": course.chat_id,
                    "correlation_id": ctx.correlation_id,
                    "payload": {
                        "owner": str(ContinuationOwner.SESSION),
                        "purpose": "step",
                        "course_id": course.id,
                        "session_index": session.session_index,
                        "step": session.step.value,
                    },
                },
            )
        )

    def _queue_freeform(self, ctx: SessionContext, question: str, *, inbound_at: datetime) -> None:
        course, session = ctx.course, ctx.session
        assert course is not None  # noqa: S101  checked by the caller
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.ENQUEUE_CONTINUATION,
                payload={
                    "chat_id": course.chat_id,
                    "correlation_id": ctx.correlation_id,
                    "payload": {
                        "owner": str(ContinuationOwner.SESSION),
                        "purpose": "freeform",
                        "course_id": course.id,
                        "question": question[:1000],
                        "topic_position": session.topic_position if session else 1,
                        "inbound_at": inbound_at.isoformat(),
                    },
                },
            )
        )

    async def _topics(
        self, course_id: int
    ) -> tuple[list[TopicSpan], dict[int, str], dict[int, list[str]]]:
        async with self._db.acquire() as conn:
            topics = await course_topics(conn, course_id)
            subs = await course_subtopics(conn, course_id)
        spans = [TopicSpan(row["position"], row["scheduled_day"]) for row in topics]
        titles = {row["position"]: row["title"] for row in topics}
        by_topic: dict[int, list[str]] = {}
        ids = {row["id"]: row["position"] for row in topics}
        for row in subs:
            by_topic.setdefault(ids.get(row["topic_id"], 0), []).append(row["title"])
        return spans, titles, by_topic

    async def _reading(self, course_id: int, topic: int) -> list[dict[str, Any]]:
        async with self._db.acquire() as conn:
            rows = await topic_reading(conn, course_id, topic)
        return [
            {
                "id": row["id"],
                "url": row["url"],
                "title": row["title"],
                "extract": (row["extract"] or "")[: self._settings.extract_max_chars],
                "extract_truncated": row["extract_truncated"],
            }
            for row in rows
            if row["extract"]
        ]

    async def _question(self, session: LearningSession, position: int) -> QuizQuestion | None:
        session_id = await self._session_id(session)
        async with self._db.acquire() as conn:
            questions = await session_questions(conn, session_id)
        return next((q for q in questions if q.position == position), None)

    async def _session_id(self, session: LearningSession) -> int:
        if session.id is not None:
            return session.id
        async with self._db.acquire() as conn:
            fresh = await open_learning_session(conn, session.course_id)
        if fresh is None or fresh.id is None:
            raise RuntimeError("a session step ran before its session was committed")
        session.id = fresh.id
        return fresh.id

    async def _closed_count(self, course_id: int, *, status: LearningStatus | None = None) -> int:
        async with self._db.acquire() as conn:
            sessions = await learning_sessions(conn, course_id)
        closed = [s for s in sessions if s.status is not LearningStatus.OPEN]
        if status is not None:
            closed = [s for s in closed if s.status is status]
        return len(closed)

    async def _sessions_with_current(self, ctx: SessionContext) -> list[LearningSession]:
        course = ctx.course
        assert course is not None  # noqa: S101  checked by the caller
        async with self._db.acquire() as conn:
            stored = await learning_sessions(conn, course.id)
        current = ctx.session
        merged = [s for s in stored if current is None or s.session_index != current.session_index]
        if current is not None:
            merged.append(current)
        return merged

    def _report(self, ctx: SessionContext, key: str, text: str, *, now: datetime) -> None:
        """Memory-layer M2. A dated line in the reported log for each session
        close, the course closing message, and each pause or resume notice."""
        stamp = now.astimezone(self.tz).strftime("%Y-%m-%d %H:%M")
        self._write_entry(
            ctx,
            key=key,
            body=f"- {stamp}: {text}",
            kind="reported",
            section=entries.REPORTED_HEADING,
        )

    def _write_entry(
        self,
        ctx: SessionContext,
        *,
        key: str,
        body: str,
        kind: str = "session",
        section: str = entries.SECTION_HEADING,
    ) -> None:
        """ADR 0013 decision 6 and ADR 0010's order: the file first, then the
        commit. A damaged marker raises and fails the run (ML-AC-2)."""
        course = ctx.course
        if course is None or not course.markdown_path:
            return
        current = self._files.read_path(course.markdown_path)
        if current is None:
            raise entries.EntryError("the course file is missing")
        updated = entries.upsert(current, kind=kind, key=key, body=body, section=section)
        if updated != current:
            self._files.write_path(course.markdown_path, updated)

    def _when(self, at: datetime) -> str:
        return at.astimezone(self.tz).strftime("%A %d %B at %H:%M")

    def _say(self, ctx: SessionContext, body: str) -> None:
        """Something Wiser starts on its own. Always subject to quiet hours."""
        self._send(ctx, body, None)

    def _reply(self, ctx: SessionContext, body: str, inbound_at: datetime | None) -> None:
        """A reply to the learner's own message. Exempt from quiet hours when
        queued within the window of it (ADR 0014)."""
        self._send(ctx, body, inbound_at)

    def _send(self, ctx: SessionContext, body: str, inbound_at: datetime | None) -> None:
        course = ctx.course
        if course is None or course.chat_id is None:
            log.warning("a session message has no chat to go to")
            return
        ctx.outcome.messages.append(
            OutboundMessage(
                target=str(course.chat_id),
                body=body,
                reason=MessageReason.REPLY,
                in_reply_to_at=inbound_at,
            )
        )


# ------------------------------------------------------------ module helpers


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _instant(value: Any) -> datetime | None:
    if not value:
        return None
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


def _jsonable(state: dict[str, Any]) -> dict[str, Any]:
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in state.items()}


def _subtopics_for(titles: list[str], part: int, span: int) -> list[str]:
    """Parameter 27: a topic's subtopics in order across its span."""
    if not titles:
        return []
    span = max(span, 1)
    size = -(-len(titles) // span)
    start = (part - 1) * size
    chosen = titles[start : start + size]
    return chosen or titles[-1:]


def _validated(
    written: QuestionSet, *, topic: int, reviews: list[int], grounded: set[int]
) -> list[dict[str, Any]]:
    """QE-AC-1 and ADR 0006 parameter 32, checked in code. A set that breaks
    a rule fails the step and is retried, never stored."""
    new = [q for q in written.questions if not q.is_review]
    review = [q for q in written.questions if q.is_review]
    if [q.format for q in new] != [f.value for f in _FORMATS]:
        raise InvalidOutputError("expected one question per format, in order")
    review = [q for q in review if q.topic_position in reviews][: len(reviews)]
    out: list[dict[str, Any]] = []
    for item in [*new, *review]:
        if item.format == QuestionFormat.MULTIPLE_CHOICE.value:
            letters = "abcdefghijklmnopqrstuvwxyz"[: len(item.options)]
            if not 3 <= len(item.options) <= 5 or item.answer_key.strip().lower() not in letters:
                raise InvalidOutputError("multiple choice needs 3 to 5 options and a valid key")
        elif not 2 <= len(item.rubric) <= 4:
            raise InvalidOutputError("a free-text rubric needs 2 to 4 points")
        position = topic if not item.is_review else item.topic_position
        options, key = list(item.options), item.answer_key.strip().lower()
        if item.format == QuestionFormat.MULTIPLE_CHOICE.value:
            options, key = _shuffled(options, key, seed=item.prompt)
        out.append(
            {
                "position": len(out) + 1,
                "topic_position": position,
                "format": item.format,
                "is_review": item.is_review,
                "prompt": item.prompt,
                "options": options or None,
                "answer_key": key
                if item.format == QuestionFormat.MULTIPLE_CHOICE.value
                else item.answer_key,
                "rubric": list(item.rubric),
                "reference": item.reference,
                "grounded": position in grounded,
            }
        )
    return out


def _shuffled(options: list[str], key: str, *, seed: str) -> tuple[list[str], str]:
    """Quiz-engine S2. The correct option's position carries no signal.

    Seeded from the question text, so a retried step that wrote the same
    question shuffles it the same way.
    """
    letters = "abcdefghijklmnopqrstuvwxyz"
    correct = options[letters.index(key)]
    order = list(options)
    random.Random(seed).shuffle(order)  # noqa: S311  position only, not security
    return order, letters[order.index(correct)]


def _review_format(previous: str | None) -> str:
    if previous == QuestionFormat.EXPLAIN_BACK.value:
        return QuestionFormat.APPLIED.value
    return QuestionFormat.EXPLAIN_BACK.value


def _as_question(data: dict[str, Any], session_id: int) -> QuizQuestion:
    return QuizQuestion(
        id=0,
        session_id=session_id,
        position=data["position"],
        topic_position=data["topic_position"],
        format=QuestionFormat(data["format"]),
        is_review=data["is_review"],
        prompt=data["prompt"],
        answer_key=data["answer_key"],
        options=data.get("options"),
        rubric=data.get("rubric") or [],
        reference=data.get("reference") or "",
        grounded=data.get("grounded", False),
    )


def _session_entry(
    session: LearningSession,
    titles: dict[int, str],
    status: LearningStatus,
    score: Decimal,
    asked: int,
    tz,
) -> str:
    day = local_date(session.closed_at or session.first_delivered_at, tz).isoformat()
    lines = [
        f"### Session {session.session_index}: {titles.get(session.topic_position, '')} ({day})",
        "",
        f"- Outcome: {status.value}",
        f"- Planned for: {session.planned_date.isoformat()}",
    ]
    if status is LearningStatus.COMPLETED:
        lines.append(f"- Score: {score:g} of {asked}")
    return "\n".join(lines)
