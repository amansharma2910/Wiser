"""Internal domain types.

M13 requires that no channel-specific type crosses the adapter boundary.
Everything below is channel neutral: a Telegram update becomes a
``NormalisedUpdate`` inside the adapter, and the worker, sender and scheduler
never see anything else.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any


class EventSource(StrEnum):
    TELEGRAM = "telegram"
    TIMER = "timer"
    # ADR 0007 decision 2. A run writes its own continuation into the inbox,
    # so the next planner step starts on the worker's one second poll rather
    # than waiting out a scheduler tick. This is the one place the inbox holds
    # something that did not happen outside the system.
    INTERNAL = "internal"


class EventKind(StrEnum):
    TEXT = "text"
    VOICE = "voice"
    UNSUPPORTED = "unsupported"
    TIMER = "timer"
    CONTINUATION = "continuation"
    # ADR 0022 decision 4. A dashboard request applied by the settings owner.
    SETTINGS = "settings"


class EventStatus(StrEnum):
    PENDING = "pending"
    CLAIMED = "claimed"
    DONE = "done"
    DEAD = "dead"


class TimerStatus(StrEnum):
    PENDING = "pending"
    FIRED = "fired"
    CANCELLED = "cancelled"


class OutboxStatus(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    DEAD = "dead"


class RunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class RejectionReason(StrEnum):
    NOT_ALLOWLISTED = "not_allowlisted"
    MALFORMED = "malformed"
    UNSUPPORTED = "unsupported"


class IngestOutcome(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    REJECTED = "rejected"


class MessageReason(StrEnum):
    REPLY = "reply"
    NUDGE = "nudge"
    ALERT = "alert"


class Transport(StrEnum):
    POLLING = "polling"
    WEBHOOK = "webhook"


@dataclass(frozen=True)
class NormalisedUpdate:
    """One inbound update, stripped of everything channel specific.

    ``raw`` is stored verbatim in the event row. It is identical for both
    transports because Telegram sends the same Update object either way, which
    is what makes AC-24 provable rather than merely likely.
    """

    update_id: int
    chat_id: int | None
    sender_id: int | None
    kind: EventKind
    text: str | None = None
    voice_file_id: str | None = None
    sent_at: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    # ADR 0021 decision 4.1. Telegram reports the length, so a note over the
    # cap is refused before any download or vendor call.
    voice_duration_secs: int | None = None


@dataclass(frozen=True)
class OutboundMessage:
    """A message to send. The target is an opaque channel address."""

    target: str
    body: str
    reason: MessageReason = MessageReason.REPLY
    idempotency_key: str | None = None
    # ADR 0014. The instant of the learner message this replies to. A reply
    # queued within the exemption window of it is sent inside quiet hours;
    # anything Wiser starts on its own, a check-in above all, leaves this unset
    # and is always held.
    in_reply_to_at: datetime | None = None


@dataclass(frozen=True)
class SendResult:
    """What the channel returned. ``provider_message_id`` is opaque."""

    provider_message_id: str


@dataclass(frozen=True)
class ChannelIdentity:
    """Who the agent is on its channel. On Telegram this is getMe."""

    id: str
    username: str | None = None
    display_name: str | None = None


@dataclass(frozen=True)
class TransportHealth:
    """M14. Channel neutral view of inbound transport health.

    On Telegram this is getWebhookInfo. The scheduler never sees that name,
    which is what keeps the webhook health poll inside the M13 boundary.
    """

    healthy: bool
    url_configured: bool
    pending_count: int = 0
    last_error_at: datetime | None = None
    last_error_message: str | None = None


@dataclass(frozen=True)
class IngestResult:
    outcome: IngestOutcome
    update_id: int | None = None
    event_id: int | None = None
    reason: RejectionReason | None = None
    correlation_id: str | None = None

    @property
    def accepted(self) -> bool:
        return self.outcome is IngestOutcome.ACCEPTED


@dataclass
class EventRecord:
    id: int
    source: EventSource
    kind: EventKind
    update_id: int | None
    timer_id: int | None
    chat_id: int | None
    sender_id: int | None
    text: str | None
    voice_file_id: str | None
    payload: dict[str, Any]
    status: EventStatus
    attempts: int
    correlation_id: str | None
    created_at: datetime
    # Set when this event was reclaimed from a run that died holding it.
    previous_run: uuid.UUID | None = None
    voice_duration_secs: int | None = None


@dataclass
class TimerRequest:
    """A follow-up timer a run asks for. Kinds are open ended, per M6."""

    kind: str
    due_at: datetime
    payload: dict[str, Any] = field(default_factory=dict)


class DomainOp(StrEnum):
    """The domain writes a run may ask for.

    ADR 0007 decision 5. ``RunOutcome`` carried only messages and timers, so a
    course row or a planner state row had no route into the single run
    transaction. Handing the handler a connection was rejected, because a
    write could then escape that boundary. Instead the handler describes what
    it wants written and the worker applies it inside the transaction it
    already owns.

    The names are a closed set on purpose: ``apply_domain_write`` raises on
    anything it does not recognise, so a typo fails the run rather than
    silently dropping a write.
    """

    SAVE_SESSION = "save_session"
    SAVE_SYLLABUS_VERSION = "save_syllabus_version"
    SUPERSEDE_SYLLABUS_VERSIONS = "supersede_syllabus_versions"
    SAVE_READ_LIST_ITEM = "save_read_list_item"
    CREATE_COURSE = "create_course"
    ENQUEUE_CONTINUATION = "enqueue_continuation"
    CANCEL_TIMERS = "cancel_timers"
    # Phase 3, ADR 0011 decision 9. The session engine's writes, applied in
    # the same transaction as everything else the run produced.
    SAVE_COURSE_STATE = "save_course_state"
    OPEN_LEARNING_SESSION = "open_learning_session"
    SAVE_LEARNING_SESSION = "save_learning_session"
    SAVE_QUESTIONS = "save_questions"
    MARK_QUESTION_ASKED = "mark_question_asked"
    SAVE_ANSWER = "save_answer"
    SAVE_GRADE = "save_grade"
    DISPUTE_GRADE = "dispute_grade"
    SAVE_REVIEW_STATE = "save_review_state"
    SAVE_FACT = "save_fact"
    MARK_FACT_SYNCED = "mark_fact_synced"
    MARK_FACT_SYNC_FAILED = "mark_fact_sync_failed"
    FORGET_FACT = "forget_fact"
    MARK_FACT_DELETED = "mark_fact_deleted"
    SAVE_CALENDAR_REQUEST = "save_calendar_request"
    # Phase 4, ADRs 0018 to 0020.
    SAVE_NUDGE = "save_nudge"
    SAVE_REPLAN_PROPOSAL = "save_replan_proposal"
    SET_REPLAN_STATUS = "set_replan_status"
    LAPSE_REPLAN_PROPOSALS = "lapse_replan_proposals"
    APPLY_REPLAN = "apply_replan"
    SAVE_VERDICT = "save_verdict"
    ADD_ALTERNATIVE = "add_alternative"
    SAVE_APPROVED_SYLLABUS_VERSION = "save_approved_syllabus_version"
    # Phase 5, ADR 0021 decision 7. The transcript of a voice event, stored
    # on the event row in the run's transaction. Audio is never written.
    SAVE_TRANSCRIPT = "save_transcript"
    # Phase 5, ADR 0022. The settings row and its audit entry, held messages
    # under new quiet hours, a check-in re-picked only if still pending, and
    # the dashboard link code's hash.
    SAVE_SETTINGS = "save_settings"
    RECOMPUTE_HELD = "recompute_held"
    REPICK_TIMER = "repick_timer"
    SAVE_LINK_CODE = "save_link_code"
    # Phase 5, ADR 0023. The calendar connection, written by the worker.
    CALENDAR_PENDING = "calendar_pending"
    CALENDAR_CONNECTED = "calendar_connected"
    CALENDAR_PENDING_CLEARED = "calendar_pending_cleared"
    CALENDAR_REMOVED = "calendar_removed"
    CALENDAR_BUSY_SET = "calendar_busy_set"


@dataclass(frozen=True)
class DomainWrite:
    """One domain write, applied inside the run transaction.

    Every op must be idempotent. M11 requires a step that executes twice to
    produce one result, and with vendor I/O inside the handler a crash can now
    land between an external effect and the commit.
    """

    op: DomainOp
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class RunOutcome:
    """What a worker run produced. Committed as one transaction, per M8."""

    messages: list[OutboundMessage] = field(default_factory=list)
    timers: list[TimerRequest] = field(default_factory=list)
    # The third list, added by ADR 0007 decision 5.
    writes: list[DomainWrite] = field(default_factory=list)
    # ADR 0022 decision 2. Callbacks the worker runs once the run's
    # transaction has committed, never before and never on failure, so the
    # live settings never show a change the database does not hold.
    after_commit: list[Any] = field(default_factory=list)


@dataclass
class RunRecord:
    id: uuid.UUID
    trigger: str
    batch_size: int
    status: RunStatus
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: int | None = None
    events_processed: int = 0
    messages_queued: int = 0
    timers_set: int = 0
    error_class: str | None = None
    correlation_id: str | None = None


# ---------------------------------------------------------------------------
# Phase 2. Model gateway, material researcher and course planner.
#
# These follow the Phase 1 rule above: neutral types live here and no vendor
# type crosses an adapter boundary. An OpenRouter completion becomes a
# ``ModelResponse`` inside wiser/gateway/openrouter.py, an Exa result becomes
# a ``SearchHit`` inside wiser/research/exa.py, and nothing downstream knows
# either vendor exists.
# ---------------------------------------------------------------------------


class TaskSlot(StrEnum):
    """M2. The named tasks a model is configured for.

    A slot with no override uses the configured default model, so adding a
    task is a new member here plus an optional environment variable, never a
    code change at the call site.
    """

    COURSE_ESTIMATE = "course_estimate"
    SYLLABUS_DRAFT = "syllabus_draft"
    RELEVANCE_JUDGEMENT = "relevance_judgement"
    REPLY_CLASSIFICATION = "reply_classification"
    QUERY_REFORMULATION = "query_reformulation"
    # Open question 4: a documented command always works, and a non-command
    # message is classified rather than guessed at.
    SETUP_CLASSIFICATION = "setup_classification"
    INTAKE_EXTRACTION = "intake_extraction"
    # Its own slot rather than INTAKE_EXTRACTION's: the answer is a number,
    # and every reply goes to the model, short ones included.
    INTAKE_MINUTES = "intake_minutes"
    # Phase 3. Each is a step of the session machine with a deadline
    # (ADR 0011 decision 4), and each carries the course's run budget scope
    # (ADR 0012).
    SESSION_LESSON = "session_lesson"
    QUIZ_QUESTIONS = "quiz_questions"
    QUIZ_GRADING = "quiz_grading"
    FREEFORM_ANSWER = "freeform_answer"
    # Phase 4 (ADR 0017 decision 7). Every one carries the course's run
    # budget scope and checks the ceiling first, degrading rather than
    # pausing the course (decision 6).
    NUDGE_LINE = "nudge_line"
    REPLAN = "replan"
    APPROVAL_INTENT = "approval_intent"
    VERIFY_INTENT = "verify_intent"
    VERIFY_GRADE = "verify_grade"
    # Phase 5 (ADR 0021 decision 6). Not an OpenRouter call: the slot names
    # the ledger row each ElevenLabs transcription writes, so voice spend is
    # counted against the same ceilings as every model call.
    TRANSCRIBE = "transcribe"


class CostSource(StrEnum):
    """Which authority priced a call.

    ADR 0008: the provider's own ``cost`` field wins, a local price table is
    the fallback, and ``UNKNOWN`` is recorded when neither can price it.
    Unknown is never written as zero, because zero is a free call and the two
    must not share a representation.
    """

    PROVIDER = "provider"
    TABLE = "table"
    UNKNOWN = "unknown"


class CallOutcome(StrEnum):
    OK = "ok"
    SCHEMA_VIOLATION = "schema_violation"
    ERROR = "error"


@dataclass(frozen=True)
class ModelMessage:
    role: str
    content: str


@dataclass(frozen=True)
class ModelUsage:
    """What a call consumed. ``cost_usd`` is None when it could not be priced."""

    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: Decimal | None = None
    cost_source: CostSource = CostSource.UNKNOWN


@dataclass(frozen=True)
class ModelResponse:
    """One completion, stripped of everything provider specific."""

    text: str
    model: str
    usage: ModelUsage = field(default_factory=ModelUsage)


@dataclass(frozen=True)
class ModelCallRecord:
    """One row of the append-only spend ledger."""

    budget_scope: str
    task_slot: TaskSlot
    model: str
    outcome: CallOutcome
    usage: ModelUsage = field(default_factory=ModelUsage)
    latency_ms: int | None = None
    attempts: int = 1
    error_class: str | None = None
    run_id: uuid.UUID | None = None
    correlation_id: str | None = None


# ------------------------------------------------------------- researcher


@dataclass(frozen=True)
class SearchHit:
    """One search result, before anything has been verified about it."""

    url: str
    title: str | None = None
    score: float | None = None
    text: str | None = None
    published_at: datetime | None = None
    # ADR 0024 decision 5. Which provider found the hit; a result set never
    # mixes providers.
    provider: str = "exa"


@dataclass(frozen=True)
class PageContent:
    """Retrieved page text. Empty text is a rejection, never an acceptance."""

    url: str
    text: str
    title: str | None = None
    published_at: datetime | None = None
    paywalled: bool = False


class Band(StrEnum):
    """ADR 0009. Where a candidate falls relative to the best score in its own
    result set, not against a global constant."""

    ACCEPT = "accept"
    ESCALATE = "escalate"
    REJECT = "reject"


class Decision(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class Judge(StrEnum):
    SCORE = "score"
    MODEL = "model"


class RejectReason(StrEnum):
    """The taxonomy the ``candidate_rejected`` event records."""

    NO_CONTENT = "no_content"
    EMPTY_CONTENT = "empty_content"
    BELOW_FLOOR = "below_floor"
    BELOW_BAND = "below_band"
    DUPLICATE = "duplicate"
    DOMAIN_CAP = "domain_cap"
    JUDGEMENT_FAILED = "judgement_failed"
    JUDGEMENT_REJECTED = "judgement_rejected"
    # ADR 0024 decision 6. An unscored Octen hit left unjudged at the cap.
    JUDGEMENT_CAP = "judgement_cap"


class BudgetKind(StrEnum):
    SEARCHES_TOPIC = "searches_topic"
    SEARCHES_COURSE = "searches_course"
    RETRIEVALS = "retrievals"
    JUDGEMENTS = "judgements"


@dataclass(frozen=True)
class ReadListItem:
    """A verified, or explicitly rejected, piece of reading.

    M4 and ADR 0009: the extract travels with the decision, because Phase 3
    writes quizzes from this text and Phase 4 grades it. A URL alone is not a
    deliverable.
    """

    topic_index: int
    url: str
    url_canonical: str
    domain: str
    decision: Decision
    reason: str
    judge: Judge
    title: str | None = None
    extract: str | None = None
    extract_truncated: bool = False
    published_at: datetime | None = None
    paywalled: bool = False
    score: float | None = None
    score_relative: float | None = None
    retrieved_at: datetime | None = None
    provider: str = "exa"  # ADR 0024 decision 8


@dataclass
class ResearchUsage:
    """The four budgets of ADR 0006 parameter 18, counted separately because
    they fail differently."""

    searches: int = 0
    retrievals: int = 0
    judgements: int = 0
    # ADR 0024 decision 7. Searches held back for the fallback provider only:
    # an ordinary search or a reformulation stops this many short of the cap.
    fallback_reserve: int = 0


@dataclass
class TopicResearch:
    """The outcome of one topic's research pass."""

    topic_index: int
    items: list[ReadListItem] = field(default_factory=list)
    unsourced_reason: str | None = None

    @property
    def accepted(self) -> list[ReadListItem]:
        return [item for item in self.items if item.decision is Decision.ACCEPTED]


# ---------------------------------------------------------------- planner


class SessionStatus(StrEnum):
    INTAKE = "intake"
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    PAUSED = "paused"
    APPROVED = "approved"
    ABANDONED = "abandoned"
    EXPIRED = "expired"
    FAILED = "failed"


TERMINAL_SESSION_STATUSES = frozenset(
    {
        SessionStatus.APPROVED,
        SessionStatus.ABANDONED,
        SessionStatus.EXPIRED,
        SessionStatus.FAILED,
    }
)


class PlannerStep(StrEnum):
    """One bounded unit of work per worker run, per ADR 0007 decision 1.

    Two of these wait for a person rather than running: ``await_length_choice``
    and ``await_approval`` end the run without enqueueing a continuation, and
    the next user message moves them on.
    """

    COLLECT_INTAKE = "collect_intake"
    ESTIMATE = "estimate"
    AWAIT_LENGTH_CHOICE = "await_length_choice"
    RESEARCH = "research"
    DRAFT = "draft"
    PRESENT = "present"
    AWAIT_APPROVAL = "await_approval"
    COMMIT_COURSE = "commit_course"
    DONE = "done"


class CourseStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class SyllabusStatus(StrEnum):
    PRESENTED = "presented"
    SUPERSEDED = "superseded"
    APPROVED = "approved"
    EXPIRED = "expired"


class OversizePath(StrEnum):
    NARROW = "narrow"
    SPLIT = "split"
    PROCEED = "proceed"


class Intent(StrEnum):
    """M7. What a reply to the syllabus meant.

    ``UNCLEAR`` is a first class answer, not a failure: the planner asks a
    clarifying question rather than guessing, because approval is the gate the
    whole phase is built around.
    """

    APPROVE = "approve"
    REVISE = "revise"
    REJECT = "reject"
    UNCLEAR = "unclear"


class IntakeField(StrEnum):
    CONCEPT = "concept"
    LEVEL = "level"
    GOAL = "goal"
    MINUTES_PER_DAY = "minutes_per_day"


# The order questions are asked in. ``next_question`` walks this, so a state
# with fields collected out of order still asks for exactly what is missing.
INTAKE_ORDER: tuple[IntakeField, ...] = (
    IntakeField.CONCEPT,
    IntakeField.LEVEL,
    IntakeField.GOAL,
    IntakeField.MINUTES_PER_DAY,
)

# Course-planner v2 M17. Captured from whatever reply states it, never asked,
# so it sits in the intake dict beside the answers but outside INTAKE_ORDER,
# which decides the next question and the turn index (ADR 0016 decision 6).
ACTIVE_DAYS_KEY = "active_days"


@dataclass
class PlannerSession:
    """The step machine's record. Authoritative for everything about a plan
    in progress, per ADR 0007 decision 3."""

    id: int
    budget_scope: str
    chat_id: int
    status: SessionStatus
    step: PlannerStep
    step_attempts: int = 0
    intake: dict[str, Any] = field(default_factory=dict)
    data: dict[str, Any] = field(default_factory=dict)
    revisions: int = 0
    usage: ResearchUsage = field(default_factory=ResearchUsage)
    ceiling_usd: Decimal | None = None
    paused_at: datetime | None = None
    paused_reason: str | None = None
    last_error: str | None = None
    course_id: int | None = None
    correlation_id: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def target(self) -> str:
        return str(self.chat_id)


@dataclass(frozen=True)
class Subtopic:
    position: int
    title: str


@dataclass(frozen=True)
class Topic:
    position: int
    title: str
    scheduled_day: int
    summary: str | None = None
    subtopics: tuple[Subtopic, ...] = ()


@dataclass(frozen=True)
class CourseRecord:
    id: int
    budget_scope: str
    concept: str
    level: str
    goal: str
    minutes_per_day: int
    start_date: date
    estimated_end_date: date
    estimated_days: int
    status: CourseStatus
    syllabus_version: int
    over_three_weeks_ack: bool = False
    oversize_path: OversizePath | None = None
    markdown_path: str | None = None
    active_days: int = 7
    # Phase 3, ADR 0011 decision 8 and ADR 0012. Everything the session
    # engine needs once the planner session that created the course is closed.
    chat_id: int | None = None
    paused_at: datetime | None = None
    paused_reason: str | None = None
    run_scope: str | None = None
    run_ceiling_usd: Decimal | None = None
    end_requested_at: datetime | None = None
    ended_at: datetime | None = None
    spend_paused_seconds: int = 0
    approved_at: datetime | None = None
    # Phase 4. The one pending request (ADR 0017 decision 3), the weekly
    # clock and review cap (ADR 0019), the first approval's figures, which a
    # re-plan never changes (ADR 0019 decision 9), and the planner session
    # the read list is keyed on (ADR 0020 decision 7).
    session_id: int | None = None
    pending_request: dict[str, Any] | None = None
    next_weekly_at: datetime | None = None
    review_cap: int | None = None
    first_estimated_days: int | None = None
    first_end_date: date | None = None

    @property
    def live(self) -> bool:
        return self.status in {CourseStatus.ACTIVE, CourseStatus.PAUSED}


# ------------------------------------------------------------- Phase 3


class ContinuationOwner(StrEnum):
    """ADR 0011 decision 6. Which machine a continuation belongs to. A
    continuation without one predates Phase 3 and is the planner's."""

    PLANNER = "planner"
    SESSION = "session"
    # Phase 4, ADR 0017 decision 1.
    NUDGE = "nudge"
    REPLAN = "replan"
    VERIFIER = "verifier"


class PauseReason(StrEnum):
    LEARNER = "learner"
    SPEND = "spend"
    # ADR 0018 decision 8. Three local days without progress.
    MISSED = "missed"


class LearningStatus(StrEnum):
    OPEN = "open"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    ABANDONED = "abandoned"


class LearningStep(StrEnum):
    """The session machine's steps. ``checkin`` and ``question`` wait for the
    learner; the rest run as continuations, one bounded step per run."""

    CHECKIN = "checkin"
    LESSON = "lesson"
    QUESTIONS = "questions"
    QUESTION = "question"
    GRADING = "grading"
    CLOSED = "closed"


class QuestionFormat(StrEnum):
    MULTIPLE_CHOICE = "multiple_choice"
    EXPLAIN_BACK = "explain_back"
    APPLIED = "applied"


class GradeBand(StrEnum):
    CORRECT = "correct"
    PARTIAL = "partial"
    WRONG = "wrong"


# ADR 0006 parameter 32. Bands score 1, 0.5 and 0.
BAND_SCORES: dict[GradeBand, Decimal] = {
    GradeBand.CORRECT: Decimal("1"),
    GradeBand.PARTIAL: Decimal("0.5"),
    GradeBand.WRONG: Decimal("0"),
}


class FactKind(StrEnum):
    MISCONCEPTION = "misconception"
    WORKED_EXPLANATION = "worked_explanation"
    PREFERENCE = "preference"


@dataclass
class LearningSession:
    """One study day's session. Authoritative for where it stands, as the
    planner record is for a plan (ADR 0011, following ADR 0007 decision 3)."""

    id: int | None
    course_id: int
    session_index: int
    topic_position: int
    status: LearningStatus
    step: LearningStep
    planned_date: date
    first_delivered_at: datetime
    started_at: datetime | None = None
    closed_at: datetime | None = None
    missed: bool | None = None
    slot_source: str | None = None
    step_attempts: int = 0
    last_error: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    # ADR 0018 decision 2. Leaving the first step, an answer, or a skip.
    # Chatter and commands are not progress.
    last_progress_at: datetime | None = None

    @property
    def anchor_at(self) -> datetime:
        """When the current stall began: the latest of the check-in's first
        delivery, the last progress, and a resume that re-armed the cadence
        (``data["nudge_anchor_at"]``, which is not progress)."""
        resumed = self.data.get("nudge_anchor_at")
        candidates = [self.first_delivered_at, self.last_progress_at]
        if resumed:
            candidates.append(datetime.fromisoformat(str(resumed)))
        return max(c for c in candidates if c is not None)


@dataclass(frozen=True)
class QuizQuestion:
    id: int
    session_id: int
    position: int
    topic_position: int
    format: QuestionFormat
    is_review: bool
    prompt: str
    answer_key: str
    options: list[str] | None = None
    rubric: list[str] = field(default_factory=list)
    reference: str = ""
    grounded: bool = False
    asked_at: datetime | None = None


@dataclass(frozen=True)
class QuizAnswer:
    id: int
    question_id: int
    answer: str
    inbound_at: datetime
    messages_joined: int = 1
    band: GradeBand | None = None
    score: Decimal | None = None
    feedback: str | None = None
    graded_via: str | None = None
    graded_at: datetime | None = None
    grading_attempts: int = 0
    disputed_at: datetime | None = None


@dataclass(frozen=True)
class ReviewState:
    course_id: int
    topic_position: int
    box: int
    due_date: date | None
    last_band: GradeBand | None = None
    last_format: str | None = None


@dataclass(frozen=True)
class LearnerFact:
    id: int
    kind: FactKind
    fact: str
    course_id: int | None = None
    topic_position: int | None = None
    mem0_id: str | None = None
    synced_at: datetime | None = None
    sync_attempts: int = 0
    forgotten_at: datetime | None = None
    mem0_deleted_at: datetime | None = None
    created_at: datetime | None = None
