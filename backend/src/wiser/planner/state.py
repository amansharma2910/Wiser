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
from datetime import date, timedelta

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


@dataclass(frozen=True)
class LengthCheck:
    estimated_days: int
    threshold_days: int

    @property
    def over_threshold(self) -> bool:
        return self.estimated_days > self.threshold_days

    @property
    def estimated_weeks(self) -> int:
        """Rounded up, because four days over two weeks is three weeks of
        calendar to a person looking at it."""
        return -(-self.estimated_days // 7)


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


def restates_concept(text: str) -> bool:
    """The edge case where a user changes their mind mid-intake.

    Deliberately narrow: an explicit restatement is honoured, an ordinary
    answer is not second-guessed. Treating every answer as a possible new
    concept would make the conversation impossible to finish.
    """
    lowered = text.strip().lower()
    return lowered.startswith(("actually", "no, ", "instead", "change that", "scratch that"))


def length_check(estimated_days: int, *, threshold_days: int) -> LengthCheck:
    return LengthCheck(estimated_days=estimated_days, threshold_days=threshold_days)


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


def end_date(start: date, estimated_days: int) -> date:
    return start + timedelta(days=max(estimated_days - 1, 0))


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
