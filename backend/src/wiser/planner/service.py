"""The course planner: one bounded step per run.

This is the step machine ADR 0007 decision 1 describes. A run does one step,
commits its result through ``RunOutcome.writes``, and enqueues a continuation
event straight into the inbox so the worker's one second poll picks up the
next step about four seconds later. A timer would have cost roughly
thirty-four, because a timer waits for the next scheduler tick.

Three properties this file has to keep, and the reasons they matter:

**Nothing escapes the run transaction.** Every durable change is a DomainWrite
on the outcome, applied by the worker inside the transaction that also commits
the outbox write, the event completion and the run record. The one exception
is the spend ledger, which ADR 0008's amendment commits separately and on
purpose.

**Vendor failures never propagate.** ADR 0007 decision 6: a model or search
failure is caught, recorded on the planner record and retried on the planner's
own schedule, so the event completes normally and its attempt budget is
untouched. A failure that escaped here would burn five attempts in five
seconds and dead letter the user's message.

**One step per run.** A user message that moves the plan forward enqueues a
continuation rather than running the next step inline, which is what keeps
every run inside the 120 second budget and keeps the agent answering while it
plans. CP-AC-8, CP-AC-9 and CP-AC-10 are the three criteria that hold this to
account.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from wiser.backoff import backoff_delay
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.faults import FaultPoint, crash_if_armed
from wiser.gateway.base import ModelError, SpendCeilingError
from wiser.gateway.service import ModelGateway
from wiser.logging import get_logger
from wiser.models import (
    ACTIVE_DAYS_KEY,
    ContinuationOwner,
    DomainOp,
    DomainWrite,
    EventRecord,
    IntakeField,
    Intent,
    MessageReason,
    OutboundMessage,
    OversizePath,
    PlannerSession,
    PlannerStep,
    ReadListItem,
    RunOutcome,
    SessionStatus,
    SyllabusStatus,
    TaskSlot,
    TimerRequest,
)
from wiser.planner import copy as say
from wiser.planner import prompts
from wiser.planner.files import CourseFileError, CourseFiles
from wiser.planner.graph import run_step_graph
from wiser.planner.markdown import course_slug, log_entry, render_course_markdown
from wiser.planner.schemas import (
    CourseEstimate,
    IntakeAnswer,
    IntakeMinutes,
    ReplyClassification,
    SetupIntent,
    SyllabusDraft,
)
from wiser.planner.state import (
    CONFIDENCE_FLOOR,
    QUESTIONS,
    RESUME_COMMAND,
    SETUP_COMMAND,
    STATUS_COMMAND,
    accept_active_days,
    accept_minutes,
    calendar_days,
    captured_fields,
    chunk_message,
    confidence_band,
    daily_minutes,
    end_date,
    intent_from_command,
    length_check,
    mentions_days,
    next_local_day,
    next_question,
    oversize_path_from,
    resolve_intent,
    revision_allowed,
    schedule_days,
    waits_for_user,
    weeks_of,
)
from wiser.repository import (
    accepted_domain_counts,
    live_course,
    open_planner_session,
    planner_session_by_id,
    read_list_for_session,
    seen_canonical_urls,
)
from wiser.research.base import SearchError
from wiser.research.service import Researcher
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

PLANNER_TIMER_KIND = "planner"
# Phase 1 commands the planner never takes, so an open setup conversation
# does not swallow behaviour CP-AC-16 asserts is unchanged.
RESERVED_COMMANDS = ("/timer",)


def _active_days(intake: dict[str, Any]) -> int:
    """Active days as captured, or every day when nothing was stated."""
    return accept_active_days(int(intake.get(ACTIVE_DAYS_KEY) or 0)) or 7


def _start_date(session: PlannerSession, now: datetime) -> date:
    return datetime.fromisoformat(
        str(session.data.get("start_date", now.date().isoformat()))
    ).date()


def _require_session(ctx: PlannerContext) -> PlannerSession:
    """Narrow the optional session where a caller has already established it.

    A plain assert would vanish under python -O, and these are control flow
    rather than documentation: reaching one means an event routed to a step
    that has no session behind it, which is a defect worth a loud failure.
    """
    if ctx.session is None:
        raise RuntimeError("planner step reached with no session loaded")
    return ctx.session


@dataclass
class PlannerContext:
    """Per-run planner state.

    The session is loaded once, mutated by every event in the batch, and
    written once at the end of the run. A batch legitimately contains a user
    message and a continuation together, because ``claim_batch`` takes
    everything claimable, and ADR 0007 decision 8 says to write for that case
    rather than against it.
    """

    outcome: RunOutcome
    run_id: uuid.UUID | None = None
    correlation_id: str | None = None
    deadline: float | None = None
    session: PlannerSession | None = None
    loaded: bool = False
    dirty: bool = False
    steps_executed: int = 0
    continuation_queued: bool = False
    log_additions: list[dict[str, str]] = field(default_factory=list)


class Planner:
    def __init__(
        self,
        *,
        db: Database,
        gateway: ModelGateway,
        researcher: Researcher,
        files: CourseFiles,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        self._db = db
        self._gateway = gateway
        self._researcher = researcher
        self._files = files
        self._settings = settings
        self._clock = clock
        self._telemetry = telemetry

    @property
    def researcher(self) -> Researcher:
        """Exposed for the diagnostic CLI, which runs one pass on its own."""
        return self._researcher

    @property
    def gateway(self) -> ModelGateway:
        return self._gateway

    @property
    def files(self) -> CourseFiles:
        """Shared with the session engine, which upserts entries into the
        file the planner wrote (ADR 0013 decision 6)."""
        return self._files

    # ------------------------------------------------------------ the seam

    def context(self, outcome: RunOutcome, **kwargs: Any) -> PlannerContext:
        budget = self._settings.planner_step_budget_seconds
        deadline = asyncio.get_running_loop().time() + budget
        return PlannerContext(outcome=outcome, deadline=deadline, **kwargs)

    async def has_open_session(self, ctx: PlannerContext) -> bool:
        """ADR 0011 decision 1: text goes to the planner first while it has a
        conversation open."""
        await self._load(ctx)
        return ctx.session is not None

    async def takes(self, event: EventRecord, ctx: PlannerContext) -> bool:
        """Whether this event belongs to the planner rather than to Phase 1."""
        await self._load(ctx)
        if event.source.value == "internal":
            # ADR 0011 decision 6. A continuation without an owner predates
            # Phase 3 and is the planner's; anything else belongs elsewhere.
            owner = event.payload.get("owner") or str(ContinuationOwner.PLANNER)
            return owner == str(ContinuationOwner.PLANNER)
        if event.source.value == "timer":
            return str(event.payload.get("timer_kind")) == PLANNER_TIMER_KIND
        text = (event.text or "").strip()
        if not text or text.lower().startswith(RESERVED_COMMANDS):
            return False
        if ctx.session is not None:
            return True
        return bool(
            SETUP_COMMAND.match(text) or STATUS_COMMAND.match(text) or RESUME_COMMAND.match(text)
        )

    async def handle(self, event: EventRecord, ctx: PlannerContext, *, now: datetime) -> bool:
        """Handle one event. Returns False when Phase 1 should answer it."""
        await self._load(ctx)
        if event.source.value == "internal":
            await self._handle_continuation(event, ctx, now=now)
            return True
        if event.source.value == "timer":
            await self._handle_timer(event, ctx, now=now)
            return True
        return await self._handle_message(event, ctx, now=now)

    async def finish(self, ctx: PlannerContext, *, now: datetime) -> None:
        """One SAVE_SESSION write for the whole run, if anything changed."""
        if ctx.session is not None and ctx.log_additions:
            # The update log is accumulated on the planner record rather than
            # appended to the file, so a retried step rewrites the same bytes
            # instead of duplicating a line. Merging here rather than only at
            # commit time is what keeps an entry written three steps earlier.
            ctx.session.data["log"] = self._log_for(ctx.session, ctx, now)
            ctx.log_additions.clear()
            ctx.dirty = True
        if not ctx.dirty or ctx.session is None:
            return
        session = ctx.session
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_SESSION,
                payload={
                    "session_id": session.id,
                    "status": session.status.value,
                    "step": session.step.value,
                    "step_attempts": session.step_attempts,
                    "intake": session.intake,
                    "data": session.data,
                    "revisions": session.revisions,
                    "usage": {
                        "searches": session.usage.searches,
                        "retrievals": session.usage.retrievals,
                        "judgements": session.usage.judgements,
                    },
                    "ceiling_usd": (
                        str(session.ceiling_usd) if session.ceiling_usd is not None else None
                    ),
                    "paused_at": session.paused_at,
                    "paused_reason": session.paused_reason,
                    "last_error": session.last_error,
                    "course_id": session.course_id,
                },
            )
        )

    # ----------------------------------------------------------- inbound

    async def _handle_message(
        self, event: EventRecord, ctx: PlannerContext, *, now: datetime
    ) -> bool:
        text = (event.text or "").strip()
        chat_id = event.chat_id
        if chat_id is None or not text:
            return False

        if ctx.session is None:
            return await self._maybe_start(text, chat_id, ctx, now=now)

        session = ctx.session
        if STATUS_COMMAND.match(text):
            # S2. A slow plan is never a mystery.
            self._say(ctx, session, say.status_line(session))
            return True
        if RESUME_COMMAND.match(text):
            await self._resume(ctx, now=now)
            return True
        setup = SETUP_COMMAND.match(text)
        if setup and session.status is not SessionStatus.INTAKE:
            self._say(ctx, session, say.ALREADY_PLANNING)
            return True
        if setup:
            # Re-seeding rather than capturing. The session row is committed
            # outside the run transaction, because the partial unique index
            # can only enforce one open conversation against a committed row,
            # so a crash between that commit and the run's leaves this very
            # message claimable again. Capturing it as an answer would store
            # the literal command as the concept, or worse as the level, and
            # a retry that produces a different result is exactly what M11
            # exists to forbid.
            await self._seed_concept((setup.group(2) or "").strip(), ctx, now=now)
            return True

        command = intent_from_command(text)
        if command and command[0] is Intent.REJECT:
            self._abandon(ctx, now=now, reason="user")
            return True

        if session.status is SessionStatus.PAUSED:
            self._say(ctx, session, say.paused_reminder(session))
            return True
        if session.status is SessionStatus.INTAKE:
            await self._capture_intake(text, ctx, now=now)
            return True
        if session.step is PlannerStep.AWAIT_LENGTH_CHOICE:
            await self._length_choice(text, ctx, now=now)
            return True
        if session.step is PlannerStep.AWAIT_APPROVAL:
            await self._approval_reply(text, ctx, now=now)
            return True

        # A message arriving while a step is in flight. Answering it here is
        # what CP-AC-9 asserts: the user is not left waiting for the plan.
        self._say(ctx, session, say.working_on_it(session))
        return True

    async def _maybe_start(
        self, text: str, chat_id: int, ctx: PlannerContext, *, now: datetime
    ) -> bool:
        """Open question 4. A command always works; anything else is classified."""
        async with self._db.acquire() as conn:
            existing = await live_course(conn)
        if existing is not None:
            # CP-AC-14 from the product end. The database enforces it too.
            if SETUP_COMMAND.match(text):
                self._reply(ctx, chat_id, say.one_course_at_a_time(existing.concept))
                return True
            return False

        command = SETUP_COMMAND.match(text)
        concept = ""
        trigger = "command"
        if command:
            concept = (command.group(2) or "").strip()
        elif STATUS_COMMAND.match(text) or RESUME_COMMAND.match(text):
            self._reply(ctx, chat_id, say.NOTHING_IN_PROGRESS)
            return True
        else:
            intent = await self._classify_setup(text, ctx, now=now)
            if intent is None or not intent.wants_course or intent.confidence < CONFIDENCE_FLOOR:
                return False
            concept = intent.concept.strip()
            trigger = "classified"

        session = await self._open_session(chat_id, ctx, now=now)
        if session is None:
            self._reply(ctx, chat_id, say.ALREADY_PLANNING)
            return True

        self._telemetry.emit(Event.INTAKE_STARTED, {"trigger": trigger})
        if concept:
            if trigger == "command":
                session.data["setup_concept"] = concept[:300]
                concept, days = await self._read_setup_concept(concept, session, ctx, now=now)
                self._capture_active_days(session, days)
            session.intake[str(IntakeField.CONCEPT)] = concept[:300]
            self._telemetry.emit(
                Event.INTAKE_FIELD_CAPTURED,
                {"field": str(IntakeField.CONCEPT), "turn_index": 0},
            )
        ctx.dirty = True
        self._ask_next(ctx, session, greeting=True)
        return True

    async def _capture_intake(self, text: str, ctx: PlannerContext, *, now: datetime) -> None:
        """M1. Partial answers persist, so an interrupted conversation resumes."""
        session = _require_session(ctx)
        field = next_question(session.intake)
        if field is None:
            await self._begin_planning(ctx, now=now)
            return

        if text.startswith("/"):
            # A command nothing recognised. Storing it as an answer is how a
            # typo ends up as somebody's stated goal.
            self._say(ctx, session, say.did_not_understand(QUESTIONS[field]))
            return

        value: Any
        if field is IntakeField.MINUTES_PER_DAY:
            minutes, days = await self._extract_minutes(text, session, ctx)
            self._capture_active_days(session, days)
            if minutes is None:
                ctx.dirty = True
                self._say(ctx, session, say.MINUTES_UNCLEAR)
                return
            value = minutes
        else:
            value, days = await self._extract_field(field, text, session, ctx, now=now)
            self._capture_active_days(session, days)
            if value is None:
                ctx.dirty = True
                self._say(ctx, session, say.did_not_understand(QUESTIONS[field]))
                return

        session.intake[str(field)] = value
        ctx.dirty = True
        self._telemetry.emit(
            Event.INTAKE_FIELD_CAPTURED,
            {"field": str(field), "turn_index": captured_fields(session.intake)},
        )

        if next_question(session.intake) is None:
            await self._begin_planning(ctx, now=now)
        else:
            self._ask_next(ctx, session)

    async def _seed_concept(self, concept: str, ctx: PlannerContext, *, now: datetime) -> None:
        """Take the concept from a /setup command, and ask whatever is next.

        Idempotent: a replayed command re-seeds the same concept and asks the
        same question, so the conversation reads identically whether or not a
        crash happened in between.
        """
        session = _require_session(ctx)
        current = session.intake.get(str(IntakeField.CONCEPT))
        # Compared on the command as typed, not on the stored concept: a
        # /setup that mentions days is condensed by the model (ADR 0016
        # decision 3), and a replay condensed differently is still a replay.
        seen = session.data.get("setup_concept", current)
        if concept and seen != concept[:300]:
            if current:
                # A changed mind, said the only way that cannot be misread.
                # The other answers were given for the old concept, so they
                # are cleared rather than mixed with the new one (v1 section
                # 12.4). No reply to a question ever does this; a prefix
                # heuristic that tried wiped intake on "No, about an hour".
                session.intake = {}
            session.data["setup_concept"] = concept[:300]
            concept, days = await self._read_setup_concept(concept, session, ctx, now=now)
            self._capture_active_days(session, days)
            session.intake[str(IntakeField.CONCEPT)] = concept[:300]
            ctx.dirty = True
            self._telemetry.emit(
                Event.INTAKE_FIELD_CAPTURED,
                {"field": str(IntakeField.CONCEPT), "turn_index": 0},
            )
        if next_question(session.intake) is None:
            await self._begin_planning(ctx, now=now)
            return
        self._ask_next(ctx, session)

    async def _begin_planning(self, ctx: PlannerContext, *, now: datetime) -> None:
        session = _require_session(ctx)
        if ACTIVE_DAYS_KEY not in session.intake:
            # CP-AC-28. Defaulted is recorded as such, so the funnel can tell
            # a learner who said "every day" from one who said nothing.
            self._telemetry.emit(
                Event.INTAKE_FIELD_CAPTURED,
                {
                    "field": ACTIVE_DAYS_KEY,
                    "turn_index": captured_fields(session.intake),
                    "stated": False,
                },
            )
        session.status = SessionStatus.PLANNING
        session.step = PlannerStep.ESTIMATE
        session.step_attempts = 0
        # Provisional: the syllabus shows dates from it, and approval
        # re-anchors it (fix course-dates-anchored-at-planning-start).
        session.data.setdefault("start_date", next_local_day(now, self._settings.tz).isoformat())
        ctx.dirty = True
        self._say(ctx, session, say.PLANNING_STARTED)
        self._queue_continuation(ctx, session)

    async def _length_choice(self, text: str, ctx: PlannerContext, *, now: datetime) -> None:
        """M5. Narrow, split or proceed, and all three do something real."""
        session = _require_session(ctx)
        path = oversize_path_from(text)
        if path is None:
            self._say(ctx, session, say.LENGTH_CHOICE_UNCLEAR)
            return

        oversize = dict(session.data.get("oversize") or {})
        oversize["path"] = path.value
        self._telemetry.emit(Event.LENGTH_WARNING_PATH_TAKEN, {"path": path.value})

        if path is OversizePath.NARROW:
            narrowed = oversize.get("narrower_concept") or ""
            session.intake[str(IntakeField.CONCEPT)] = narrowed
            oversize["narrowed_to"] = narrowed
            session.step = PlannerStep.ESTIMATE
            self._say(ctx, session, say.narrowed_to(narrowed))
        elif path is OversizePath.SPLIT:
            sequence = list(oversize.get("split_sequence") or [])
            first = sequence[0] if sequence else session.intake.get(str(IntakeField.CONCEPT), "")
            session.intake[str(IntakeField.CONCEPT)] = first
            oversize["narrowed_to"] = first
            session.step = PlannerStep.ESTIMATE
            self._say(ctx, session, say.split_into(sequence))
        else:
            oversize["acknowledged"] = True
            session.step = PlannerStep.RESEARCH
            self._say(ctx, session, say.PROCEEDING_ANYWAY)

        session.data["oversize"] = oversize
        session.step_attempts = 0
        ctx.dirty = True
        ctx.log_additions.append(
            log_entry(now, f"Length warning resolved by choosing to {path.value}.")
        )
        self._queue_continuation(ctx, session)

    async def _approval_reply(self, text: str, ctx: PlannerContext, *, now: datetime) -> None:
        """M7. The gate the whole phase is built around."""
        session = _require_session(ctx)
        command = intent_from_command(text)
        if command is not None:
            intent, note = command
            via = "command"
            confidence = 1.0
        else:
            classification = await self._classify_reply(text, session, ctx, now=now)
            if classification is None:
                self._say(ctx, session, say.CLASSIFICATION_FAILED)
                return
            intent = resolve_intent(classification.intent, classification.confidence)
            note = classification.revision_request.strip()
            via = "model"
            confidence = classification.confidence

        self._telemetry.emit(
            Event.REPLY_CLASSIFIED,
            {
                "intent": str(intent),
                "confidence_band": confidence_band(confidence),
                "via": via,
            },
        )

        if intent is Intent.UNCLEAR:
            self._say(ctx, session, say.APPROVAL_UNCLEAR)
            return
        if intent is Intent.REJECT:
            self._abandon(ctx, now=now, reason="user")
            return
        if intent is Intent.APPROVE:
            version = int(session.data.get("version", 1))
            self._telemetry.emit(
                Event.SYLLABUS_APPROVED,
                {
                    "version": version,
                    "revisions_before_approval": session.revisions,
                    "elapsed_s_from_intake_start": self._elapsed(session, now),
                },
            )
            session.step = PlannerStep.COMMIT_COURSE
            session.step_attempts = 0
            session.status = SessionStatus.PLANNING
            ctx.dirty = True
            ctx.log_additions.append(log_entry(now, f"Syllabus version {version} approved."))
            self._say(ctx, session, say.APPROVED_WORKING)
            self._queue_continuation(ctx, session)
            return

        # A revision.
        version = int(session.data.get("version", 1))
        within_cap = revision_allowed(session.revisions, cap=self._settings.syllabus_revision_cap)
        self._telemetry.emit(
            Event.SYLLABUS_REVISION_REQUESTED, {"version": version, "within_cap": within_cap}
        )
        if not within_cap:
            # CP-AC-7. The cap ends an unproductive loop rather than refusing
            # the user outright: approving what exists is still available.
            self._say(ctx, session, say.revision_cap_reached(self._settings.syllabus_revision_cap))
            return
        session.revisions += 1
        session.data["revision_note"] = note or text[:500]
        session.step = PlannerStep.DRAFT
        session.step_attempts = 0
        session.status = SessionStatus.PLANNING
        ctx.dirty = True
        ctx.log_additions.append(
            log_entry(now, f"Revision {session.revisions} requested on version {version}.")
        )
        self._say(ctx, session, say.REVISING)
        self._queue_continuation(ctx, session)

    # --------------------------------------------------- continuations

    async def _handle_continuation(
        self, event: EventRecord, ctx: PlannerContext, *, now: datetime
    ) -> None:
        session_id = event.payload.get("session_id")
        step = event.payload.get("step")
        if ctx.session is None or ctx.session.id != session_id:
            await self._load_session(session_id, ctx)
        session = ctx.session
        if session is None:
            log.info("continuation for a session that no longer exists", extra={"step": step})
            return
        if str(session.step) != str(step):
            # A duplicate or stale continuation. The step it names is already
            # done, so doing nothing is the idempotent answer and is what
            # keeps CP-AC-11 true for a redelivered event.
            log.info(
                "ignoring a stale continuation",
                extra={"named_step": str(step), "current_step": str(session.step)},
            )
            return
        if ctx.steps_executed:
            # One step per run. A second continuation in the same batch waits
            # for the next run rather than extending this one past its budget.
            self._queue_continuation(ctx, session)
            return
        await self._execute_step(ctx, now=now)

    async def _handle_timer(
        self, event: EventRecord, ctx: PlannerContext, *, now: datetime
    ) -> None:
        payload = event.payload.get("payload") or {}
        session_id = payload.get("session_id")
        purpose = str(payload.get("purpose", ""))
        if ctx.session is None or ctx.session.id != session_id:
            await self._load_session(session_id, ctx)
        session = ctx.session
        if session is None:
            return

        if purpose == "research_retry":
            if ctx.steps_executed == 0:
                await self._execute_step(ctx, now=now)
            return
        if purpose == "step_retry":
            if ctx.steps_executed == 0:
                await self._execute_step(ctx, now=now)
            return
        if purpose == "reminder":
            # S3 and CP-AC-17. One chase, then the draft expires.
            if session.status is SessionStatus.AWAITING_APPROVAL and not session.data.get(
                "reminded"
            ):
                session.data["reminded"] = True
                ctx.dirty = True
                self._say(ctx, session, say.REMINDER)
            return
        if purpose == "expiry" and session.status is SessionStatus.AWAITING_APPROVAL:
            session.status = SessionStatus.EXPIRED
            ctx.dirty = True
            self._telemetry.emit(
                Event.INTAKE_ABANDONED,
                {"fields_captured": captured_fields(session.intake), "reason": "expiry"},
            )
            self._say(ctx, session, say.EXPIRED)
            self._cancel_timers(ctx, session)

    # --------------------------------------------------------- the steps

    async def _execute_step(self, ctx: PlannerContext, *, now: datetime) -> None:
        """One bounded step, with every vendor failure absorbed here.

        ADR 0007 decision 6 is the rule: nothing raised by a vendor leaves
        this method. The event completes, its attempt budget is untouched,
        and the planner retries on its own schedule.
        """
        session = _require_session(ctx)
        step = session.step
        started = self._clock.now()
        ctx.steps_executed += 1

        try:
            async with asyncio.timeout(self._settings.planner_step_budget_seconds):
                if step is PlannerStep.ESTIMATE:
                    await self._step_estimate(ctx, now=now)
                elif step is PlannerStep.RESEARCH:
                    await self._step_research(ctx, now=now)
                elif step is PlannerStep.DRAFT:
                    await self._step_draft(ctx, now=now)
                elif step is PlannerStep.PRESENT:
                    await self._step_present(ctx, now=now)
                elif step is PlannerStep.COMMIT_COURSE:
                    await self._step_commit(ctx, now=now)
                else:
                    log.info(
                        "continuation named a step that does nothing",
                        extra={"planner_step": str(step)},
                    )
                    return
        except SpendCeilingError as exc:
            self._pause_for_budget(ctx, exc, now=now)
            return
        except (ModelError, SearchError, CourseFileError, TimeoutError, OSError) as exc:
            self._step_failed(ctx, step, exc, now=now)
            return

        duration_ms = int((self._clock.now() - started).total_seconds() * 1000)
        self._telemetry.emit(
            Event.PLANNER_STEP_COMPLETED,
            {
                "step": str(step),
                "duration_ms": duration_ms,
                "handoff_gap_s": self._handoff_gap(session, started),
            },
        )
        session.data["last_step_at"] = self._clock.now().isoformat()
        session.step_attempts = 0
        session.last_error = None
        ctx.dirty = True

    async def _step_estimate(self, ctx: PlannerContext, *, now: datetime) -> None:
        """M5 and M6. Size the course and lay out its topics."""
        session = _require_session(ctx)
        intake = session.intake
        estimate = await self._graph_call(
            slot=TaskSlot.COURSE_ESTIMATE,
            schema=CourseEstimate,
            system=prompts.ESTIMATE_SYSTEM,
            prompt=prompts.estimate_prompt(
                concept=str(intake.get("concept", "")),
                level=str(intake.get("level", "")),
                goal=str(intake.get("goal", "")),
                minutes_per_day=int(intake.get("minutes_per_day", 20)),
                revision_note=session.data.get("revision_note"),
            ),
            ctx=ctx,
        )

        days = schedule_days(len(estimate.topics), estimate.estimated_days)
        topics = [
            {
                "position": index + 1,
                "title": topic.title,
                "summary": topic.summary,
                "scheduled_day": days[index],
                "subtopics": [
                    {"position": position + 1, "title": sub.title}
                    for position, sub in enumerate(topic.subtopics)
                ],
            }
            for index, topic in enumerate(estimate.topics)
        ]
        length = calendar_days(estimate.estimated_days, _active_days(intake))
        session.data["estimate"] = {
            "estimated_days": estimate.estimated_days,
            "rationale": estimate.rationale,
            "topics": topics,
        }

        # M5 as amended. The warning is about how long the learner will be
        # at it, so it reads calendar time, not study days.
        check = length_check(length, threshold_days=self._settings.course_length_warning_days)
        self._telemetry.emit(
            Event.LENGTH_ESTIMATE_PRODUCED,
            {"estimated_weeks": check.estimated_weeks, "over_threshold": check.over_threshold},
        )

        already_chosen = (session.data.get("oversize") or {}).get("path")
        if check.over_threshold and not already_chosen:
            session.data["oversize"] = {
                "warned": True,
                "narrower_concept": estimate.narrower_concept,
                "split_sequence": list(estimate.split_sequence),
            }
            session.step = PlannerStep.AWAIT_LENGTH_CHOICE
            ctx.dirty = True
            for chunk in self._chunks(
                say.length_warning(
                    weeks=check.estimated_weeks,
                    narrower=estimate.narrower_concept,
                    sequence=list(estimate.split_sequence),
                )
            ):
                self._say(ctx, session, chunk)
            return

        session.data["research_index"] = 1
        session.step = PlannerStep.RESEARCH
        ctx.dirty = True
        self._say(ctx, session, say.estimate_done(check.estimated_weeks, len(topics)))
        self._queue_continuation(ctx, session)

    async def _step_research(self, ctx: PlannerContext, *, now: datetime) -> None:
        """One topic per step, because a whole pass cannot fit in the budget."""
        session = _require_session(ctx)
        topics = (session.data.get("estimate") or {}).get("topics") or []
        index = int(session.data.get("research_index", 1))
        if index > len(topics):
            session.step = PlannerStep.DRAFT
            ctx.dirty = True
            self._queue_continuation(ctx, session)
            return

        topic = topics[index - 1]
        async with self._db.acquire() as conn:
            seen = await seen_canonical_urls(conn, session.id)
            domains = await accepted_domain_counts(conn, session.id)

        outcome = await self._researcher.research_topic(
            course_id=session.budget_scope,
            budget_scope=session.budget_scope,
            topic_index=index,
            topic_title=str(topic["title"]),
            concept=str(session.intake.get("concept", "")),
            level=str(session.intake.get("level", "")),
            goal=str(session.intake.get("goal", "")),
            usage=session.usage,
            seen=seen,
            domain_counts=domains,
            ceiling=session.ceiling_usd,
            deadline=ctx.deadline,
            run_id=ctx.run_id,
            correlation_id=ctx.correlation_id,
        )
        for item in outcome.items:
            ctx.outcome.writes.append(self._read_list_write(session.id, item))
        if not outcome.accepted:
            unsourced = list(session.data.get("unsourced") or [])
            if index not in unsourced:
                unsourced.append(index)
            session.data["unsourced"] = unsourced

        session.data["research_index"] = index + 1
        session.step = PlannerStep.RESEARCH if index < len(topics) else PlannerStep.DRAFT
        ctx.dirty = True
        if index == 1 or index == len(topics):
            self._say(ctx, session, say.research_progress(index, len(topics)))
        self._queue_continuation(ctx, session)

    async def _step_draft(self, ctx: PlannerContext, *, now: datetime) -> None:
        session = _require_session(ctx)
        topics = (session.data.get("estimate") or {}).get("topics") or []
        reading = await self._reading_by_topic(session.id)
        draft = await self._graph_call(
            slot=TaskSlot.SYLLABUS_DRAFT,
            schema=SyllabusDraft,
            system=prompts.DRAFT_SYSTEM,
            prompt=prompts.draft_prompt(
                concept=str(session.intake.get("concept", "")),
                level=str(session.intake.get("level", "")),
                goal=str(session.intake.get("goal", "")),
                minutes_per_day=int(session.intake.get("minutes_per_day", 20)),
                estimated_days=int((session.data.get("estimate") or {}).get("estimated_days", 14)),
                active_days=_active_days(session.intake),
                topics=topics,
                reading=reading,
                unsourced=list(session.data.get("unsourced") or []),
                revision_note=session.data.get("revision_note"),
            ),
            ctx=ctx,
        )
        session.data["draft"] = {
            "overview": draft.overview,
            "sequencing_rationale": draft.sequencing_rationale,
            "topic_notes": [
                {"position": note.position, "rationale": note.rationale}
                for note in draft.topic_notes
            ],
            "closing": draft.closing,
        }
        session.data["version"] = int(session.data.get("version", 0)) + 1
        session.step = PlannerStep.PRESENT
        ctx.dirty = True
        self._queue_continuation(ctx, session)

    async def _step_present(self, ctx: PlannerContext, *, now: datetime) -> None:
        """M6. The syllabus, with only verified links and the gaps named."""
        session = _require_session(ctx)
        estimate = session.data.get("estimate") or {}
        topics = estimate.get("topics") or []
        draft = session.data.get("draft") or {}
        reading = await self._reading_by_topic(session.id)
        unsourced = list(session.data.get("unsourced") or [])
        version = int(session.data.get("version", 1))

        body = say.syllabus(
            concept=str(session.intake.get("concept", "")),
            days=int(estimate.get("estimated_days", 14)),
            active_days=_active_days(session.intake),
            start=_start_date(session, now),
            minutes_per_day=int(session.intake.get("minutes_per_day", 20)),
            overview=str(draft.get("overview", "")),
            topics=topics,
            notes={
                int(note["position"]): str(note["rationale"])
                for note in draft.get("topic_notes", [])
            },
            reading=reading,
            unsourced=unsourced,
            closing=str(draft.get("closing", "")),
            version=version,
        )
        for chunk in self._chunks(body):
            self._say(ctx, session, chunk)

        content = {
            "version": version,
            "estimate": estimate,
            "draft": draft,
            "unsourced": unsourced,
            "reading": {str(key): value for key, value in reading.items()},
        }
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_SYLLABUS_VERSION,
                payload={
                    "session_id": session.id,
                    "version": version,
                    "status": SyllabusStatus.PRESENTED.value,
                    "content": content,
                    "presented_at": now,
                },
            )
        )
        # M8. The previous version is retained as superseded rather than edited.
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SUPERSEDE_SYLLABUS_VERSIONS,
                payload={"session_id": session.id, "version": version},
            )
        )
        self._telemetry.emit(
            Event.SYLLABUS_PRESENTED,
            {
                "version": version,
                "topic_count": len(topics),
                "subtopic_count": sum(len(topic.get("subtopics", [])) for topic in topics),
                "sourced_topic_count": len(topics) - len(unsourced),
                "unsourced_topic_count": len(unsourced),
            },
        )

        session.status = SessionStatus.AWAITING_APPROVAL
        session.step = PlannerStep.AWAIT_APPROVAL
        session.data["reminded"] = False
        session.data["presented_at"] = now.isoformat()
        ctx.dirty = True
        ctx.log_additions.append(log_entry(now, f"Syllabus version {version} presented."))
        # S3. One chase, then expiry, so a draft nobody answers closes.
        ctx.outcome.timers.append(
            TimerRequest(
                kind=PLANNER_TIMER_KIND,
                due_at=now + timedelta(hours=self._settings.draft_reminder_hours),
                payload={"session_id": session.id, "purpose": "reminder"},
            )
        )
        ctx.outcome.timers.append(
            TimerRequest(
                kind=PLANNER_TIMER_KIND,
                due_at=now + timedelta(hours=self._settings.draft_expiry_hours),
                payload={"session_id": session.id, "purpose": "expiry"},
            )
        )

    async def _step_commit(self, ctx: PlannerContext, *, now: datetime) -> None:
        """CP-AC-5. The file first, then the row, as ADR 0010 orders them."""
        session = _require_session(ctx)
        estimate = session.data.get("estimate") or {}
        draft = session.data.get("draft") or {}
        topics = estimate.get("topics") or []
        reading = await self._reading_by_topic(session.id)
        unsourced = list(session.data.get("unsourced") or [])
        version = int(session.data.get("version", 1))
        notes = {
            int(note["position"]): str(note["rationale"]) for note in draft.get("topic_notes", [])
        }
        intake = session.intake
        # The course starts the day after approval in local time, whatever day
        # planning began, so a draft approved late is not late from session 1.
        start = next_local_day(now, self._settings.tz)
        session.data["start_date"] = start.isoformat()
        days = int(estimate.get("estimated_days", self._settings.course_default_days))
        active = _active_days(intake)
        length = calendar_days(days, active)
        finish = end_date(start, length)
        oversize = session.data.get("oversize")
        slug = course_slug(str(intake.get("concept", "course")), session.budget_scope)

        content = render_course_markdown(
            concept=str(intake.get("concept", "")),
            level=str(intake.get("level", "")),
            goal=str(intake.get("goal", "")),
            minutes_per_day=int(intake.get("minutes_per_day", 20)),
            start=start,
            end=finish,
            estimated_days=days,
            active_days=active,
            syllabus_version=version,
            overview=str(draft.get("overview", "")),
            sequencing_rationale=str(draft.get("sequencing_rationale", "")),
            topics=[{**topic, "rationale": notes.get(topic["position"])} for topic in topics],
            reading=reading,
            unsourced=unsourced,
            oversize=oversize,
            log=self._log_for(session, ctx, now),
            closing=str(draft.get("closing", "")),
            now=now,
        )
        path = self._files.write(slug, content)
        # Manual test 14 and CP-AC-12. The file exists and the row does not,
        # which is the window ADR 0010's write ordering creates.
        crash_if_armed(self._settings.fault_injection, FaultPoint.CRASH_AFTER_MARKDOWN)

        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.CREATE_COURSE,
                payload={
                    "budget_scope": session.budget_scope,
                    "session_id": session.id,
                    "concept": str(intake.get("concept", "")),
                    "level": str(intake.get("level", "")),
                    "goal": str(intake.get("goal", "")),
                    "minutes_per_day": int(intake.get("minutes_per_day", 20)),
                    "start_date": start,
                    "estimated_end_date": finish,
                    "estimated_days": days,
                    "active_days": active,
                    "over_three_weeks_ack": bool((oversize or {}).get("acknowledged")),
                    "oversize_path": (oversize or {}).get("path"),
                    "syllabus_version": version,
                    "markdown_path": str(path),
                    "topics": topics,
                    # ADR 0011 decision 8 and ADR 0012. The session engine
                    # messages and budgets the course after this session
                    # closes, so what it needs is copied onto the course.
                    "chat_id": session.chat_id,
                    "run_scope": f"run-{session.budget_scope}",
                    "run_ceiling_usd": str(self._settings.course_run_ceiling_usd),
                },
            )
        )
        # Session-engine M1. The session engine schedules the first check-in
        # from the approval instant in local time (ADR 0011 decision 8). A
        # continuation it owns, enqueued in the same commit as the course,
        # is the whole hand-off: the planner learns nothing about sessions.
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.ENQUEUE_CONTINUATION,
                payload={
                    "chat_id": session.chat_id,
                    "correlation_id": ctx.correlation_id,
                    "payload": {
                        "owner": str(ContinuationOwner.SESSION),
                        "purpose": "start",
                        "planner_session_id": session.id,
                    },
                },
            )
        )
        self._cancel_timers(ctx, session)

        session.status = SessionStatus.APPROVED
        session.step = PlannerStep.DONE
        session.data["log"] = self._log_for(session, ctx, now)
        ctx.log_additions.clear()
        ctx.dirty = True
        self._telemetry.emit(
            Event.COURSE_CREATED,
            {
                "course_id": session.budget_scope,
                "topic_count": len(topics),
                "subtopic_count": sum(len(topic.get("subtopics", [])) for topic in topics),
                "planned_weeks": weeks_of(length),
                "over_three_weeks_ack": bool((oversize or {}).get("acknowledged")),
            },
        )
        self._say(
            ctx,
            session,
            say.course_created(
                concept=str(intake.get("concept", "")),
                start=start,
                end=finish,
                topic_count=len(topics),
            ),
        )

    # ----------------------------------------------------- model helpers

    async def _graph_call(self, *, slot, schema, system, prompt, ctx):
        """One model call, through a graph built for this step and discarded.

        The three nodes are the phases ADR 0007 decision 3 keeps: prepare the
        prompt from the planner record, call the gateway, shape the validated
        result. Nothing here survives the step.
        """
        session = ctx.session

        async def prepare(state):
            return {**state, "prompt": prompt, "system": system, "phase": "prepared"}

        async def call(state):
            response = await self._gateway.structured(
                slot,
                schema=schema,
                system=state["system"],
                prompt=state["prompt"],
                budget_scope=session.budget_scope,
                ceiling=session.ceiling_usd,
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
                deadline=ctx.deadline,
            )
            return {**state, "response": response, "phase": "called"}

        async def shape(state):
            return {**state, "result": state["response"], "phase": "shaped"}

        return await run_step_graph(
            context={"session_id": session.id, "step": str(session.step)},
            prepare=prepare,
            call=call,
            shape=shape,
        )

    async def _classify_setup(
        self, text: str, ctx: PlannerContext, *, now: datetime
    ) -> SetupIntent | None:
        """Open question 4's non-command path.

        Attributed to a per-day unattributed scope rather than to a course,
        because no course exists yet and a scope that never resets would
        eventually refuse every classification forever once it reached the
        ceiling. The per-day scope still bounds a loop of stray messages,
        which is what the ceiling is for.
        """
        scope = f"unattributed-{now.astimezone(self._settings.tz).date().isoformat()}"
        try:
            return await self._gateway.structured(
                TaskSlot.SETUP_CLASSIFICATION,
                schema=SetupIntent,
                system=prompts.SETUP_SYSTEM,
                prompt=prompts.setup_prompt(text),
                budget_scope=scope,
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
            )
        except ModelError as exc:
            log.info(
                "setup classification unavailable; treating the message as ordinary",
                extra={"error_class": type(exc).__name__},
            )
            return None

    async def _classify_reply(
        self, text: str, session: PlannerSession, ctx: PlannerContext, *, now: datetime
    ) -> ReplyClassification | None:
        summary = str((session.data.get("draft") or {}).get("overview", ""))[:400]
        try:
            return await self._gateway.structured(
                TaskSlot.REPLY_CLASSIFICATION,
                schema=ReplyClassification,
                system=prompts.CLASSIFY_SYSTEM,
                prompt=prompts.classify_prompt(reply=text, syllabus_summary=summary),
                budget_scope=session.budget_scope,
                ceiling=session.ceiling_usd,
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
            )
        except ModelError as exc:
            log.warning("reply classification failed", extra={"error_class": type(exc).__name__})
            return None

    async def _extract_field(
        self,
        field: IntakeField,
        text: str,
        session: PlannerSession,
        ctx: PlannerContext,
        *,
        now: datetime,
    ) -> tuple[str | None, int | None]:
        """Read one intake answer, and any active days, out of a reply.

        A short reply is taken at face value without a model call, which is
        the common case and costs nothing, unless it mentions days, in which
        case the model reads the count out of it (ADR 0016 decision 1). A
        failed call keeps the raw text for the field and captures no days
        (CP-AC-29).
        """
        cleaned = text.strip()
        if len(cleaned) <= 80 and "?" not in cleaned and not mentions_days(cleaned):
            return cleaned[:300], None
        try:
            answer = await self._gateway.structured(
                TaskSlot.INTAKE_EXTRACTION,
                schema=IntakeAnswer,
                system=prompts.INTAKE_SYSTEM,
                prompt=prompts.intake_prompt(question=QUESTIONS[field], reply=cleaned),
                budget_scope=session.budget_scope,
                ceiling=session.ceiling_usd,
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
            )
        except ModelError:
            return cleaned[:300], None
        days = accept_active_days(answer.active_days)
        return (answer.value[:300] if answer.understood else None), days

    async def _read_setup_concept(
        self, concept: str, session: PlannerSession, ctx: PlannerContext, *, now: datetime
    ) -> tuple[str, int | None]:
        """ADR 0016 decision 3. "/setup Rust, weekdays only" is a concept and a
        count. Anything without a day phrase is stored raw, as before."""
        if not mentions_days(concept):
            return concept, None
        value, days = await self._extract_field(IntakeField.CONCEPT, concept, session, ctx, now=now)
        return (value or concept), days

    def _capture_active_days(self, session: PlannerSession, days: int | None) -> None:
        """M17. The latest statement wins; nothing stated changes nothing."""
        if days is None:
            return
        session.intake[ACTIVE_DAYS_KEY] = days
        self._telemetry.emit(
            Event.INTAKE_FIELD_CAPTURED,
            {
                "field": ACTIVE_DAYS_KEY,
                "turn_index": captured_fields(session.intake),
                "stated": True,
            },
        )

    async def _extract_minutes(
        self, text: str, session: PlannerSession, ctx: PlannerContext
    ) -> tuple[int | None, int | None]:
        """The daily time, in minutes, out of a reply in the learner's words.

        Unlike the other fields every reply goes to the model, short ones
        included, because "1 hour" is as short as "20" and means something
        else. Nothing but a bounded integer is ever returned: a failed call
        or an unclear reply asks again rather than storing text. Active days
        stated in the same reply come back too, and a weekly total is spread
        over them in code (M18).
        """
        try:
            answer = await self._gateway.structured(
                TaskSlot.INTAKE_MINUTES,
                schema=IntakeMinutes,
                system=prompts.INTAKE_MINUTES_SYSTEM,
                prompt=prompts.intake_minutes_prompt(
                    question=QUESTIONS[IntakeField.MINUTES_PER_DAY], reply=text.strip()
                ),
                budget_scope=session.budget_scope,
                ceiling=session.ceiling_usd,
                run_id=ctx.run_id,
                correlation_id=ctx.correlation_id,
            )
        except ModelError as exc:
            log.warning("minutes extraction failed", extra={"error_class": type(exc).__name__})
            return None, None
        days = accept_active_days(answer.active_days)
        if not answer.understood:
            return None, days
        spread_over = days or _active_days(session.intake)
        minutes = daily_minutes(answer.minutes, per_week=answer.per_week, active_days=spread_over)
        return accept_minutes(minutes), days

    # ------------------------------------------------------------ plumbing

    async def _load(self, ctx: PlannerContext) -> None:
        if ctx.loaded:
            return
        async with self._db.acquire() as conn:
            ctx.session = await open_planner_session(conn)
        ctx.loaded = True

    async def _load_session(self, session_id: Any, ctx: PlannerContext) -> None:
        if not isinstance(session_id, int):
            return
        async with self._db.acquire() as conn:
            ctx.session = await planner_session_by_id(conn, session_id)
        ctx.loaded = True

    async def _open_session(
        self, chat_id: int, ctx: PlannerContext, *, now: datetime
    ) -> PlannerSession | None:
        """Opened outside the run transaction on purpose.

        The partial unique index is what enforces one open conversation, and
        it can only do that against a committed row. Everything the session
        then accumulates goes through RunOutcome as usual.
        """
        scope = f"setup-{uuid.uuid4().hex[:12]}"
        async with self._db.transaction() as conn:
            from wiser.repository import insert_planner_session

            session_id = await insert_planner_session(
                conn,
                budget_scope=scope,
                chat_id=chat_id,
                correlation_id=ctx.correlation_id,
                now=now,
            )
        if session_id is None:
            await self._load(ctx)
            return None
        await self._load_session(session_id, ctx)
        return ctx.session

    async def _reading_by_topic(self, session_id: int) -> dict[int, list[dict[str, Any]]]:
        """CP-AC-4. Only what the researcher accepted ever reaches a syllabus."""
        async with self._db.acquire() as conn:
            items = await read_list_for_session(conn, session_id, accepted_only=True)
        reading: dict[int, list[dict[str, Any]]] = {}
        for item in items:
            reading.setdefault(item.topic_index, []).append(
                {
                    "url": item.url,
                    "title": item.title,
                    "reason": item.reason,
                    "extract_truncated": item.extract_truncated,
                }
            )
        return reading

    def _read_list_write(self, session_id: int, item: ReadListItem) -> DomainWrite:
        return DomainWrite(
            op=DomainOp.SAVE_READ_LIST_ITEM,
            payload={
                "session_id": session_id,
                "topic_index": item.topic_index,
                "url": item.url,
                "url_canonical": item.url_canonical,
                "domain": item.domain,
                "title": item.title,
                "extract": item.extract,
                "extract_truncated": item.extract_truncated,
                "published_at": item.published_at,
                "paywalled": item.paywalled,
                "score": item.score,
                "score_relative": item.score_relative,
                "decision": item.decision.value,
                "reason": item.reason,
                "judge": item.judge.value,
                "retrieved_at": item.retrieved_at,
                "provider": item.provider,
            },
        )

    def _queue_continuation(self, ctx: PlannerContext, session: PlannerSession) -> None:
        """ADR 0007 decision 2. The run writes its own next step into the inbox."""
        if waits_for_user(session.step) or session.step is PlannerStep.DONE:
            return
        if ctx.continuation_queued:
            return
        ctx.continuation_queued = True
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.ENQUEUE_CONTINUATION,
                payload={
                    "chat_id": session.chat_id,
                    "correlation_id": ctx.correlation_id,
                    "payload": {
                        "session_id": session.id,
                        "step": session.step.value,
                        "owner": str(ContinuationOwner.PLANNER),
                    },
                },
            )
        )

    def _cancel_timers(self, ctx: PlannerContext, session: PlannerSession) -> None:
        ctx.outcome.writes.append(
            # ADR 0011 decision 5: only the planner's own timers.
            DomainWrite(
                op=DomainOp.CANCEL_TIMERS,
                payload={"session_id": session.id, "kind": PLANNER_TIMER_KIND},
            )
        )

    def _pause_for_budget(
        self, ctx: PlannerContext, exc: SpendCeilingError, *, now: datetime
    ) -> None:
        """ADR 0008. Pause and wait for an explicit resume, never abort.

        An aborted half-plan throws away everything already paid for, which is
        the opposite of what a cost control is for.
        """
        session = _require_session(ctx)
        session.status = SessionStatus.PAUSED
        session.paused_at = now
        session.paused_reason = "spend_ceiling"
        ctx.dirty = True
        self._telemetry.emit(
            Event.COURSE_PAUSED_FOR_BUDGET,
            {"course_id": session.budget_scope, "step": str(session.step)},
        )
        log.warning(
            "course paused on the spend ceiling",
            extra={"budget_scope": session.budget_scope, "planner_step": str(session.step)},
        )
        self._say(
            ctx,
            session,
            say.paused_for_budget(spend=exc.spend_usd, ceiling=exc.ceiling_usd, step=session.step),
        )

    async def _resume(self, ctx: PlannerContext, *, now: datetime) -> None:
        session = _require_session(ctx)
        if session.status is not SessionStatus.PAUSED:
            # The edge case: a resume for something that was never paused is
            # refused with an explanation rather than silently raising a
            # ceiling nobody reached.
            self._say(ctx, session, say.NOT_PAUSED)
            return
        spent = await self._gateway.spend(session.budget_scope)
        session.ceiling_usd = spent + self._settings.course_spend_ceiling_usd
        paused_s = int((now - session.paused_at).total_seconds()) if session.paused_at else 0
        session.status = SessionStatus.PLANNING
        session.paused_at = None
        session.paused_reason = None
        session.step_attempts = 0
        ctx.dirty = True
        self._telemetry.emit(
            Event.COURSE_RESUMED,
            # The session-engine tracking plan gives this Phase 2 event a
            # pause_reason; a planning pause is always a spend pause.
            {"course_id": session.budget_scope, "paused_s": paused_s, "pause_reason": "spend"},
        )
        ctx.log_additions.append(
            log_entry(now, f"Resumed after a spend pause; ceiling raised to {session.ceiling_usd}.")
        )
        self._say(ctx, session, say.resumed(session.ceiling_usd, session.step))
        self._queue_continuation(ctx, session)

    def _step_failed(
        self, ctx: PlannerContext, step: PlannerStep, exc: Exception, *, now: datetime
    ) -> None:
        """ADR 0007 decision 6 and ADR 0006 parameter 15."""
        session = _require_session(ctx)
        session.step_attempts += 1
        session.last_error = f"{type(exc).__name__}: {exc}"[:500]
        ctx.dirty = True
        error_class = type(exc).__name__
        log.warning(
            "planner step failed",
            extra={
                "planner_step": str(step),
                "attempt": session.step_attempts,
                "error_class": error_class,
            },
        )
        self._telemetry.emit(
            Event.PLANNER_STEP_FAILED,
            {"step": str(step), "error_class": error_class, "attempt": session.step_attempts},
        )

        if session.step_attempts >= self._settings.planner_step_max_attempts:
            session.status = SessionStatus.FAILED
            self._say(ctx, session, say.PLANNING_FAILED)
            self._cancel_timers(ctx, session)
            return

        schedule = (
            self._settings.research_retry_schedule
            if isinstance(exc, SearchError)
            else self._settings.outbox_backoff_schedule
        )
        delay = backoff_delay(session.step_attempts, schedule, jitter=False)
        purpose = "research_retry" if isinstance(exc, SearchError) else "step_retry"
        if isinstance(exc, SearchError):
            self._telemetry.emit(
                Event.RESEARCH_RETRY_SCHEDULED,
                {
                    "course_id": session.budget_scope,
                    "attempt": session.step_attempts,
                    "delay_s": int(delay),
                    "error_class": error_class,
                },
            )
        ctx.outcome.timers.append(
            TimerRequest(
                kind=PLANNER_TIMER_KIND,
                due_at=now + timedelta(seconds=delay),
                payload={"session_id": session.id, "purpose": purpose},
            )
        )

    def _abandon(self, ctx: PlannerContext, *, now: datetime, reason: str) -> None:
        """M13. Nothing orphaned: no course row, no pending timer, no continuation."""
        session = _require_session(ctx)
        session.status = SessionStatus.ABANDONED
        session.step = PlannerStep.DONE
        ctx.dirty = True
        self._telemetry.emit(
            Event.INTAKE_ABANDONED,
            {"fields_captured": captured_fields(session.intake), "reason": reason},
        )
        self._cancel_timers(ctx, session)
        self._say(ctx, session, say.ABANDONED)

    def _log_for(
        self, session: PlannerSession, ctx: PlannerContext, now: datetime
    ) -> list[dict[str, str]]:
        return [*(session.data.get("log") or []), *ctx.log_additions]

    def _elapsed(self, session: PlannerSession, now: datetime) -> int:
        if session.created_at is None:
            return 0
        return int((now - session.created_at).total_seconds())

    def _handoff_gap(self, session: PlannerSession, started: datetime) -> float | None:
        """CP-AC-10. The gap since the previous step committed.

        This is the only number that holds ADR 0007's reason for choosing a
        continuation event over a timer to account.
        """
        previous = session.data.get("last_step_at")
        if not previous:
            return None
        try:
            return round((started - datetime.fromisoformat(str(previous))).total_seconds(), 2)
        except ValueError:
            return None

    def _chunks(self, body: str) -> list[str]:
        return chunk_message(body, limit=self._settings.message_chunk_chars)

    def _say(self, ctx: PlannerContext, session: PlannerSession, body: str) -> None:
        self._reply(ctx, session.chat_id, body)

    def _reply(self, ctx: PlannerContext, chat_id: int, body: str) -> None:
        ctx.outcome.messages.append(
            OutboundMessage(target=str(chat_id), body=body, reason=MessageReason.REPLY)
        )

    def _ask_next(
        self, ctx: PlannerContext, session: PlannerSession, *, greeting: bool = False
    ) -> None:
        field = next_question(session.intake)
        if field is None:
            return
        question = QUESTIONS[field]
        self._say(ctx, session, say.intake_question(question, greeting=greeting))
