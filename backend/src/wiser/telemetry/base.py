"""The telemetry interface and the event taxonomy.

ADR 0004 binds four constraints on this layer, and they are constraints
rather than advice:

1. Postgres remains the system of record. Everything emitted here is also
   reconstructable by SQL against events, timers, outbox and runs.
2. Emission is fire and forget. ``emit`` is synchronous and never awaits a
   network call, so a PostHog outage cannot slow a run down, let alone fail
   one.
3. Emission goes through this adapter. No vendor type appears outside it.
4. No message content and no raw Telegram user ID is ever emitted.

The taxonomy below is the tracking plan's table, transcribed. The plan's prose
says seventeen events and its table lists eighteen; the table is taken as
authoritative and the discrepancy is recorded as deviation 4 in
docs/features/event-backbone_doc.md.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Protocol


class Event(StrEnum):
    EVENT_RECEIVED = "event_received"
    EVENT_REJECTED = "event_rejected"
    RUN_STARTED = "run_started"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"
    MESSAGE_QUEUED = "message_queued"
    MESSAGE_SENT = "message_sent"
    MESSAGE_FAILED = "message_failed"
    TIMER_SCHEDULED = "timer_scheduled"
    TIMER_FIRED = "timer_fired"
    QUIET_HOURS_HELD = "quiet_hours_held"
    QUIET_HOURS_VIOLATED = "quiet_hours_violated"
    DUPLICATE_DELIVERY_DETECTED = "duplicate_delivery_detected"
    AMBIGUOUS_SEND_RESENT = "ambiguous_send_resent"
    WEBHOOK_DRAIN_RUN = "webhook_drain_run"
    WEBHOOK_HEALTH_CHANGED = "webhook_health_changed"
    ALERT_RAISED = "alert_raised"
    DEAD_LETTER_CREATED = "dead_letter_created"

    # ----------------------------------------------------------- Phase 2
    # The three Phase 2 tracking plans, transcribed. Phase 1's eighteen
    # events are unchanged: run_completed already carried model, tokens and
    # cost as properties, emitted as null by design, and they carry real
    # values from this phase with no change to the event's shape.

    # docs/metrics/model-gateway_tracking_plan.md, five events.
    MODEL_CALL_COMPLETED = "model_call_completed"
    MODEL_CALL_FAILED = "model_call_failed"
    MODEL_SCHEMA_VIOLATION = "model_schema_violation"
    SPEND_CEILING_REACHED = "spend_ceiling_reached"
    SPEND_THRESHOLD_ALERTED = "spend_threshold_alerted"

    # docs/metrics/material-researcher_tracking_plan.md, seven events.
    SEARCH_ISSUED = "search_issued"
    CANDIDATE_ACCEPTED = "candidate_accepted"
    CANDIDATE_REJECTED = "candidate_rejected"
    JUDGEMENT_ESCALATED = "judgement_escalated"
    RESEARCH_BUDGET_EXHAUSTED = "research_budget_exhausted"
    TOPIC_LEFT_UNSOURCED = "topic_left_unsourced"
    RESEARCH_RETRY_SCHEDULED = "research_retry_scheduled"

    # docs/metrics/course-planner_tracking_plan.md, fourteen events.
    INTAKE_STARTED = "intake_started"
    INTAKE_FIELD_CAPTURED = "intake_field_captured"
    INTAKE_ABANDONED = "intake_abandoned"
    LENGTH_ESTIMATE_PRODUCED = "length_estimate_produced"
    LENGTH_WARNING_PATH_TAKEN = "length_warning_path_taken"
    SYLLABUS_PRESENTED = "syllabus_presented"
    REPLY_CLASSIFIED = "reply_classified"
    SYLLABUS_REVISION_REQUESTED = "syllabus_revision_requested"
    SYLLABUS_APPROVED = "syllabus_approved"
    COURSE_CREATED = "course_created"
    COURSE_PAUSED_FOR_BUDGET = "course_paused_for_budget"
    COURSE_RESUMED = "course_resumed"
    PLANNER_STEP_COMPLETED = "planner_step_completed"
    PLANNER_STEP_FAILED = "planner_step_failed"

    # docs/metrics/session-engine_tracking_plan.md. Fifteen events, two of
    # which are the Phase 2 pause and resume events above, gaining a property.
    CHECKIN_SENT = "checkin_sent"
    CHECKIN_HELD = "checkin_held"
    CHECKIN_SNOOZED = "checkin_snoozed"
    SESSION_STARTED = "session_started"
    LESSON_SENT = "lesson_sent"
    SESSION_COMPLETED = "session_completed"
    SESSION_SKIPPED = "session_skipped"
    COURSE_PAUSED_BY_LEARNER = "course_paused_by_learner"
    COURSE_COMPLETED = "course_completed"
    COURSE_ABANDONED = "course_abandoned"
    COMMAND_RECEIVED = "command_received"
    FREEFORM_QUESTION_ANSWERED = "freeform_question_answered"
    QUIET_HOURS_EXEMPTED = "quiet_hours_exempted"

    # docs/metrics/quiz-engine_tracking_plan.md, six events.
    QUESTION_ASKED = "question_asked"
    ANSWER_RECEIVED = "answer_received"
    ANSWER_GRADED = "answer_graded"
    GRADING_DELAYED = "grading_delayed"
    REVIEW_SCHEDULED = "review_scheduled"
    GRADE_DISPUTED = "grade_disputed"

    # docs/metrics/memory-layer_tracking_plan.md, five events.
    FACT_WRITTEN = "fact_written"
    FACT_SYNCED = "fact_synced"
    FACTS_RECALLED = "facts_recalled"
    MEMORY_UNAVAILABLE = "memory_unavailable"
    FACT_FORGOTTEN = "fact_forgotten"

    # docs/metrics/slot-picker_tracking_plan.md, five events.
    SLOT_PICKED = "slot_picked"
    CALENDAR_CALL_FAILED = "calendar_call_failed"
    CALENDAR_CONNECTED = "calendar_connected"
    CALENDAR_DISCONNECTED = "calendar_disconnected"
    CALENDAR_RECONNECT_REQUESTED = "calendar_reconnect_requested"

    # docs/metrics/nudge-policy_tracking_plan.md, five events.
    NUDGE_SENT = "nudge_sent"
    NUDGE_DROPPED = "nudge_dropped"
    STALL_ENDED = "stall_ended"
    COURSE_PAUSED_FOR_MISSED = "course_paused_for_missed"
    NUDGE_GUARD_EXITED = "nudge_guard_exited"

    # docs/metrics/weekly-replan_tracking_plan.md, seven events.
    WEEKLY_SUMMARY_SENT = "weekly_summary_sent"
    REPLAN_PROPOSED = "replan_proposed"
    REPLAN_DISCARDED = "replan_discarded"
    REPLAN_REMINDED = "replan_reminded"
    REPLAN_APPROVED = "replan_approved"
    REPLAN_LAPSED = "replan_lapsed"
    TOPIC_REINFORCED = "topic_reinforced"

    # docs/metrics/material-verifier_tracking_plan.md, six events.
    VERIFY_REQUESTED = "verify_requested"
    VERIFY_CONFIRMATION_OFFERED = "verify_confirmation_offered"
    SOURCE_VERIFIED = "source_verified"
    SOURCE_UNREADABLE = "source_unreadable"
    ALTERNATIVES_OFFERED = "alternatives_offered"
    ALTERNATIVES_RESOLVED = "alternatives_resolved"

    # docs/metrics/voice-answers_tracking_plan.md, five events.
    VOICE_RECEIVED = "voice_received"
    VOICE_TRANSCRIBED = "voice_transcribed"
    VOICE_REJECTED = "voice_rejected"
    VOICE_REFUSED = "voice_refused"
    VOICE_FAILED = "voice_failed"

    # docs/metrics/dashboard_tracking_plan.md, nine events.
    DASHBOARD_SIGNIN_CHECKED = "dashboard_signin_checked"
    TELEGRAM_LINK_REQUESTED = "telegram_link_requested"
    TELEGRAM_LINK_COMPLETED = "telegram_link_completed"
    TELEGRAM_LINK_FAILED = "telegram_link_failed"
    DASHBOARD_VIEW_OPENED = "dashboard_view_opened"
    SETTINGS_CHANGE_SUBMITTED = "settings_change_submitted"
    SETTINGS_CHANGE_APPLIED = "settings_change_applied"
    CALENDAR_CONNECT_STARTED = "calendar_connect_started"
    CALENDAR_CONNECT_FAILED = "calendar_connect_failed"
    # Slot-picker C2: counts only, never a calendar id or name.
    CALENDARS_CHOSEN = "calendars_chosen"

    # docs/metrics/search-fallback_tracking_plan.md, one event, and the
    # short circuit's opening (search-fallback C1).
    SEARCH_COMPLETED = "search_completed"
    SEARCH_CIRCUIT_OPENED = "search_circuit_opened"


# Constraint 4. Anything matching these names is stripped before emission,
# as a backstop against a careless call site.
FORBIDDEN_PROPERTIES = frozenset(
    {
        "text",
        "body",
        "message",
        "content",
        "sender_id",
        "chat_id",
        "telegram_user_id",
        "target",
        "email",
        # Phase 2, named by the ADR 0006 amendment. ADR 0008 forbids a prompt
        # or a completion leaving the process, and a backstop that does not
        # name them enforces nothing. "query" covers the search terms,
        # "syllabus" and "extract" cover the two largest pieces of generated
        # and retrieved text.
        "prompt",
        "completion",
        "query",
        "syllabus",
        "extract",
        # Phase 3. No lesson, question, answer, rubric, feedback, fact or URL
        # leaves the process, and nothing from the learner's calendar either
        # (the four Phase 3 tracking plans).
        "lesson",
        "question",
        "answer",
        "rubric",
        "feedback",
        "fact",
        "url",
        "summary",
        "attendees",
        "description",
        # Phase 5. Nothing spoken, and no credential the dashboard handles,
        # leaves the process (VA-AC-15, the dashboard tracking plan).
        "transcript",
        "audio",
        "file_id",
        "token",
        "code",
        "link_code",
        # Slot-picker C2. A calendar id can be an email address.
        "calendar_id",
        "calendar_ids",
        "calendar_name",
    }
)


def scrub(properties: dict[str, Any] | None) -> dict[str, Any]:
    if not properties:
        return {}
    return {k: v for k, v in properties.items() if k not in FORBIDDEN_PROPERTIES}


class Telemetry(Protocol):
    def emit(self, event: Event, properties: dict[str, Any] | None = None) -> None:
        """Record an event. Must never block and must never raise."""
        ...

    async def start(self) -> None: ...

    async def close(self) -> None: ...


class NullTelemetry:
    """Used when no PostHog key is configured. Emission becomes a no-op."""

    def emit(self, event: Event, properties: dict[str, Any] | None = None) -> None:
        return None

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None


class MemoryTelemetry:
    """Records events in memory so tests can assert on them."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        # What call sites actually passed, before the scrub. A "no content"
        # assertion must read these: the scrubbed list can never fail one.
        self.raw: list[tuple[str, dict[str, Any]]] = []

    def emit(self, event: Event, properties: dict[str, Any] | None = None) -> None:
        self.raw.append((str(event), dict(properties or {})))
        self.events.append((str(event), scrub(properties)))

    def count(self, event: Event) -> int:
        return sum(1 for name, _ in self.events if name == str(event))

    def properties_for(self, event: Event) -> list[dict[str, Any]]:
        return [props for name, props in self.events if name == str(event)]

    def clear(self) -> None:
        self.events.clear()
        self.raw.clear()

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None
