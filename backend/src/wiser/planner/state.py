"""The planner's pure arithmetic.

No I/O, no database, no clock beyond what is passed in. Everything here is a
decision the step machine takes, separated from the step machine so the
decisions can be tested without a database, which ADR 0007 records as a
precondition rather than a nicety: the handler had no unit coverage at all
before this phase and the seam is being rewritten.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from zoneinfo import ZoneInfo

from wiser.models import (
    INTAKE_ORDER,
    IntakeField,
    Intent,
    OversizePath,
    PlannerStep,
    SessionStatus,
)

# Commands always work, whatever a model thinks of the wording around them.
# M7 and open question 4 both settle on the same arrangement: a documented
# command that is never misread, with natural language classified as a
# fallback rather than as the primary path.
SETUP_COMMAND = re.compile(r"^/(setup|start|learn)\b(.*)$", re.IGNORECASE | re.DOTALL)
APPROVE_COMMAND = re.compile(r"^/approve\b", re.IGNORECASE)
REVISE_COMMAND = re.compile(r"^/revise\b\s*(.*)$", re.IGNORECASE | re.DOTALL)
CANCEL_COMMAND = re.compile(r"^/(cancel|abandon|stop)\b", re.IGNORECASE)
STATUS_COMMAND = re.compile(r"^/status\b", re.IGNORECASE)
RESUME_COMMAND = re.compile(r"^/resume\b", re.IGNORECASE)
NARROW_COMMAND = re.compile(r"^/narrow\b", re.IGNORECASE)
SPLIT_COMMAND = re.compile(r"^/split\b", re.IGNORECASE)
PROCEED_COMMAND = re.compile(r"^/proceed\b", re.IGNORECASE)

# A classification below this is treated as unclear. The planner asks rather
# than acts, which is the behaviour CP-AC-6 pins down.
CONFIDENCE_FLOOR = 0.75

QUESTIONS: dict[IntakeField, str] = {
    IntakeField.CONCEPT: "What do you want to learn? Name the concept or subject.",
    IntakeField.LEVEL: (
        "Where are you starting from? Beginner, some exposure, or already working with it?"
    ),
    IntakeField.GOAL: "What do you want to be able to do at the end?",
    IntakeField.MINUTES_PER_DAY: "How many minutes a day can you give it?",
}

DEFAULT_MINUTES = 20
MIN_MINUTES = 5
MAX_MINUTES = 240

DEFAULT_ACTIVE_DAYS = 7

# ADR 0016 decision 1. A short reply is stored verbatim without a model call,
# unless it says something about which days the learner studies, in which
# case the extraction slot reads the count out of it. Deliberately generous:
# a false match costs one short call that returns 0, a miss is a silent 7.
DAY_KEYWORDS = re.compile(
    r"\b(weekdays?|weekends?|daily|every\s+day|days?\s+off|"
    r"days?\s+(?:a|per)\s+week|times\s+(?:a|per)\s+week|a\s+week)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LengthCheck:
    estimated_days: int
    threshold_days: int

    @property
    def over_threshold(self) -> bool:
        return self.estimated_days > self.threshold_days

    @property
    def estimated_weeks(self) -> int:
        return weeks_of(self.estimated_days)


def weeks_of(calendar_days: int) -> int:
    """Rounded up, because four days over two weeks is three weeks of
    calendar to a person looking at it.

    The one place a weeks figure is computed. The length check, the syllabus
    summary and the course_created telemetry all read it, so they cannot
    disagree (CP-AC-24).
    """
    return -(-calendar_days // 7)


def next_question(intake: dict) -> IntakeField | None:
    """Which field is still missing. None when intake is complete.

    Walks the fixed order rather than tracking a position, so a state with
    fields collected out of order, which is what happens when a user answers
    two questions in one message, still asks for exactly what is missing.
    """
    for field in INTAKE_ORDER:
        value = intake.get(str(field))
        if value is None or (isinstance(value, str) and not value.strip()):
            return field
    return None


def intake_complete(intake: dict) -> bool:
    return next_question(intake) is None


def captured_fields(intake: dict) -> int:
    return sum(1 for field in INTAKE_ORDER if intake.get(str(field)))


def accept_minutes(minutes: int) -> int | None:
    """The bounds on a daily time read by the model.

    The model turns the learner's wording into a number. Whether that number
    is a sensible daily commitment is decided here, so a misread cannot put
    a ten hour day into a syllabus prompt.
    """
    if minutes < MIN_MINUTES or minutes > MAX_MINUTES:
        return None
    return minutes


def mentions_days(text: str) -> bool:
    """ADR 0016 decision 1: does a short reply need reading for active days?"""
    return bool(DAY_KEYWORDS.search(text))


def accept_active_days(days: int) -> int | None:
    """M17. A count of 1 to 7, or nothing. 0 is the model's "not stated", and
    "8 days a week" is ignored rather than asked about (open question 2)."""
    if days < 1 or days > 7:
        return None
    return days


def daily_minutes(minutes: int, *, per_week: bool, active_days: int) -> int:
    """M18. A weekly total spread over the days studied, halves rounded up.

    The model reports what the learner said; the division happens here, so
    "5 hours a week" over 7 days is 43 every time rather than whatever a
    model rounds it to. The caller still holds the result to the 5 to 240
    bounds through ``accept_minutes``.
    """
    if not per_week:
        return minutes
    days = accept_active_days(active_days) or DEFAULT_ACTIVE_DAYS
    return (2 * minutes + days) // (2 * days)


def calendar_days(study_days: int, active_days: int) -> int:
    """M19. How long the course runs on the calendar.

    The estimate is in study days, one session each (ADR 0016 decision 8). At
    7 days a week the two are equal, so every learner who says nothing about
    days gets exactly the dates v1 gave them.
    """
    days = accept_active_days(active_days) or DEFAULT_ACTIVE_DAYS
    if study_days <= 0:
        return study_days
    return -(-study_days * 7 // days)


def study_day_date(start: date, scheduled_day: int, *, study_days: int, active_days: int) -> date:
    """M3 as clarified: the date a study-day index is shown as.

    ``scheduled_day`` is stored as a study-day index and never as a date,
    because the Phase 3 schedule slides. For display it is spread across the
    calendar length in proportion, which at 7 days a week is the index itself.
    """
    if study_days <= 0 or scheduled_day <= 1:
        return start
    length = calendar_days(study_days, active_days)
    offset = (scheduled_day - 1) * length // study_days
    return start + timedelta(days=min(offset, max(length - 1, 0)))


def length_check(calendar_length: int, *, threshold_days: int) -> LengthCheck:
    """M5 as amended: the warning measures calendar time, not study days."""
    return LengthCheck(estimated_days=calendar_length, threshold_days=threshold_days)


def schedule_days(topic_count: int, total_days: int) -> list[int]:
    """Which day of the course each topic starts on.

    Computed here rather than asked of a model: it is arithmetic, a model
    would occasionally get it wrong, and a wrong schedule is the kind of
    error a reader notices and loses confidence over.
    """
    if topic_count <= 0:
        return []
    span = max(total_days, topic_count)
    step = span / topic_count
    return [min(int(index * step) + 1, span) for index in range(topic_count)]


def next_local_day(now: datetime, tz: ZoneInfo) -> date:
    """The day after an instant, in the configured timezone.

    The one place a course's start is computed (fix
    course-dates-anchored-at-planning-start). The planner uses it for the
    provisional start shown in the syllabus and again at approval, and the
    session engine's first check-in reads the result rather than computing
    its own, so the two cannot disagree.
    """
    return now.astimezone(tz).date() + timedelta(days=1)


def end_date(start: date, calendar_length: int) -> date:
    """The last day of a course ``calendar_length`` days long, inclusive."""
    return start + timedelta(days=max(calendar_length - 1, 0))


def oversize_path_from(text: str) -> OversizePath | None:
    """Which of the three the user chose, by command or by plain word."""
    if NARROW_COMMAND.match(text) or "narrow" in text.lower():
        return OversizePath.NARROW
    if SPLIT_COMMAND.match(text) or "split" in text.lower():
        return OversizePath.SPLIT
    if PROCEED_COMMAND.match(text) or any(
        word in text.lower() for word in ("proceed", "anyway", "carry on", "go ahead")
    ):
        return OversizePath.PROCEED
    return None


def intent_from_command(text: str) -> tuple[Intent, str] | None:
    """An unambiguous intent, or None when the reply needs classifying."""
    stripped = text.strip()
    if APPROVE_COMMAND.match(stripped):
        return Intent.APPROVE, ""
    revise = REVISE_COMMAND.match(stripped)
    if revise:
        return Intent.REVISE, revise.group(1).strip()
    if CANCEL_COMMAND.match(stripped):
        return Intent.REJECT, ""
    return None


def resolve_intent(intent: str, confidence: float) -> Intent:
    """CP-AC-6. A low confidence classification is unclear, not a guess."""
    if confidence < CONFIDENCE_FLOOR:
        return Intent.UNCLEAR
    try:
        return Intent(intent)
    except ValueError:
        return Intent.UNCLEAR


def confidence_band(confidence: float) -> str:
    if confidence >= 0.9:
        return "high"
    if confidence >= CONFIDENCE_FLOOR:
        return "medium"
    return "low"


def revision_allowed(revisions: int, *, cap: int) -> bool:
    """M8 and CP-AC-7. The cap counts revisions already made.

    With a cap of three, the first three requests are honoured and the fourth
    is refused, which is what the acceptance criterion asserts.
    """
    return revisions < cap


def is_open(status: SessionStatus) -> bool:
    return status in {
        SessionStatus.INTAKE,
        SessionStatus.PLANNING,
        SessionStatus.AWAITING_APPROVAL,
        SessionStatus.PAUSED,
    }


def waits_for_user(step: PlannerStep) -> bool:
    """Steps that end the run without enqueueing a continuation.

    ADR 0007 decision 2 chains steps by a self-enqueued event. These two are
    the exceptions, because what they are waiting for is a person.
    """
    return step in {PlannerStep.AWAIT_LENGTH_CHOICE, PlannerStep.AWAIT_APPROVAL}


def chunk_message(body: str, *, limit: int) -> list[str]:
    """S1. A syllabus split into messages Telegram will accept whole.

    The channel adapter truncates anything over 4096 characters, so a
    syllabus that is not chunked here loses its tail silently, which is the
    failure S1 exists to prevent. Splitting happens on paragraph boundaries
    where possible, because a syllabus cut mid-sentence reads as a bug.
    """
    text = body.strip()
    if len(text) <= limit:
        return [text] if text else []

    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        window = remaining[:limit]
        split_at = window.rfind("\n\n")
        if split_at < limit // 2:
            split_at = window.rfind("\n")
        if split_at < limit // 2:
            split_at = window.rfind(" ")
        if split_at <= 0:
            split_at = limit
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    if remaining:
        chunks.append(remaining)
    return [chunk for chunk in chunks if chunk]
