"""The session engine's pure decisions.

No I/O, no database, no clock beyond what is passed in, for the same reason
``planner/state.py`` exists: every routing and scheduling decision here is
unit-testable without a database, and the routing table in particular is the
thing SE-AC-10 and SE-AC-11 hold to account.

ADR 0011 decisions 2 and 3 are the shape of this module. Commands are one
deterministic table matched before anything else and never passed through a
model. Inside a session, routing is state-first: an open question means free
text is its answer. There is no prefix heuristic of the kind that caused the
restates-concept-wipes-intake defect, and nothing here can clear state.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from wiser.models import GradeBand, ReviewState

SESSION_TIMER_KIND = "session"


class Command(StrEnum):
    STATUS = "status"
    PAUSE = "pause"
    RESUME = "resume"
    LATER = "later"
    SKIP = "skip"
    END_COURSE = "endcourse"
    MEMORY = "memory"
    FORGET = "forget"
    DISPUTE = "dispute"
    HELP = "help"
    SETUP = "setup"
    UNKNOWN = "unknown"


# The command table (ADR 0011 decision 2). "/stop", "/cancel" and "/abandon"
# map to HELP on purpose: ending a course takes /endcourse and a confirmation
# (session-engine v2 M18), so a habitual word can never discard one.
_COMMANDS: dict[str, Command] = {
    "status": Command.STATUS,
    "pause": Command.PAUSE,
    "resume": Command.RESUME,
    "later": Command.LATER,
    "snooze": Command.LATER,
    "skip": Command.SKIP,
    "endcourse": Command.END_COURSE,
    "memory": Command.MEMORY,
    "forget": Command.FORGET,
    "dispute": Command.DISPUTE,
    "help": Command.HELP,
    "commands": Command.HELP,
    "stop": Command.HELP,
    "cancel": Command.HELP,
    "abandon": Command.HELP,
    "setup": Command.SETUP,
    "start": Command.SETUP,
    "learn": Command.SETUP,
}

# Phase 1 keeps these during a course (SE-AC-11: /timer still reaches it).
RESERVED_COMMANDS = ("/timer",)

_COMMAND = re.compile(r"^/([a-z_]+)(?:@\w+)?\b\s*(.*)$", re.IGNORECASE | re.DOTALL)

# A readiness reply at the check-in step. Deterministic: anything else leaves
# the session at its first step, which loses nothing (SE-AC-2).
_READY = re.compile(
    r"^\s*(ready|i'?m ready|yes|yep|yeah|y|ok|okay|sure|go|let'?s go|let'?s do it|"
    r"start|go ahead|lets go|now|ready now|i am ready)\b[\s!.]*$",
    re.IGNORECASE,
)
_CONFIRM = re.compile(r"^\s*(yes|y|yes please|confirm|yes, end it|end it)[\s!.]*$", re.IGNORECASE)
_QUESTION_START = re.compile(
    r"^\s*(what|why|how|when|where|who|which|is|are|can|could|does|do|should|would|"
    r"explain|tell me)\b",
    re.IGNORECASE,
)
# Memory-layer M3: a stated preference, recognised in routing rather than by
# a model, so recording it costs no call.
_PREFERENCE = re.compile(
    r"^\s*(please (use|give|keep|make|add|include|be)|i prefer|i'?d prefer|i would prefer|"
    r"i like (more|fewer|less|shorter|longer)|more (worked )?examples|fewer|less theory|"
    r"shorter (lessons|sessions)|use more|keep it (short|brief))\b",
    re.IGNORECASE,
)
# Quiz-engine S4. Graded wrong without a model call.
_NON_ANSWER = re.compile(
    r"^\s*(i don'?t know|idk|no idea|not sure|dunno|i have no idea|pass|\?+|-+)[\s!.]*$",
    re.IGNORECASE,
)


def parse_command(text: str) -> tuple[Command, str] | None:
    """The command and its argument, or None for free text."""
    match = _COMMAND.match(text.strip())
    if not match:
        return None
    return _COMMANDS.get(match.group(1).lower(), Command.UNKNOWN), match.group(2).strip()


def is_reserved(text: str) -> bool:
    return text.strip().lower().startswith(RESERVED_COMMANDS)


def is_ready(text: str) -> bool:
    return bool(_READY.match(text))


def is_confirmation(text: str) -> bool:
    return bool(_CONFIRM.match(text))


def is_question(text: str) -> bool:
    stripped = text.strip()
    return stripped.endswith("?") or bool(_QUESTION_START.match(stripped))


def is_preference(text: str) -> bool:
    return bool(_PREFERENCE.match(text))


def is_non_answer(text: str) -> bool:
    return not text.strip() or bool(_NON_ANSWER.match(text))


# ------------------------------------------------------------ the schedule


@dataclass(frozen=True)
class TopicSpan:
    position: int
    scheduled_day: int


def session_topic(session_index: int, topics: list[TopicSpan]) -> int:
    """ADR 0006 parameter 27. Session N covers the topic whose study-day span
    contains N. A topic's span runs from its ``scheduled_day`` to the day
    before the next topic's; the last topic runs to the end of the course."""
    ordered = sorted(topics, key=lambda topic: (topic.scheduled_day, topic.position))
    chosen = ordered[0].position
    for topic in ordered:
        if topic.scheduled_day <= session_index:
            chosen = topic.position
    return chosen


def topic_last_session(topic_position: int, topics: list[TopicSpan], planned: int) -> int:
    """The last session of a topic's span. ADR 0006 parameter 30: a topic
    enters review when this session completes, never while still taught."""
    ordered = sorted(topics, key=lambda topic: (topic.scheduled_day, topic.position))
    for index, topic in enumerate(ordered):
        if topic.position == topic_position:
            if index + 1 < len(ordered):
                return max(ordered[index + 1].scheduled_day - 1, topic.scheduled_day)
            return max(planned, topic.scheduled_day)
    return planned


def subtopic_part(session_index: int, topic_position: int, topics: list[TopicSpan]) -> int:
    """Which day of its span a session is, from 1. Subtopics are taken in
    order across the span (parameter 27)."""
    for topic in topics:
        if topic.position == topic_position:
            return max(session_index - topic.scheduled_day + 1, 1)
    return 1


def local_date(instant: datetime, tz: ZoneInfo) -> date:
    return instant.astimezone(tz).date()


def missed(first_delivered_at: datetime, left_first_step_at: datetime, tz: ZoneInfo) -> bool:
    """Session-engine v2 M19 and ADR 0006 parameter 36. Missed when the
    session leaves its first step after the end of the local day on which
    its check-in was first delivered. A snooze or a hold does not move it."""
    return local_date(left_first_step_at, tz) > local_date(first_delivered_at, tz)


def slip_days(planned: date, completed: date) -> int:
    return max((completed - planned).days, 0)


def projected_end(
    *, approved_end: date, today: date, remaining_sessions: int, active_days: int
) -> date:
    """M8. Where the course ends if every remaining session runs on its next
    study day from today. Never earlier than the approved end date, which
    never changes."""
    if remaining_sessions <= 0:
        return max(today, approved_end)
    calendar = -(-remaining_sessions * 7 // max(min(active_days, 7), 1))
    return max(today + timedelta(days=calendar), approved_end)


# ----------------------------------------------------------------- reviews


def next_box(box: int, band: GradeBand) -> int:
    """ADR 0006 parameter 29. Correct moves up one box, wrong returns to the
    first, partial stays. Box 5 means retired."""
    if band is GradeBand.CORRECT:
        return box + 1
    if band is GradeBand.WRONG:
        return 1
    return box


def review_due(today: date, box: int, intervals: list[int]) -> date | None:
    """The next review date for a box, or None once past the last interval."""
    if box > len(intervals):
        return None
    return today + timedelta(days=intervals[box - 1])


def due_reviews(states: list[ReviewState], today: date, *, cap: int) -> tuple[list[int], int]:
    """QE-AC-9. The topics due today, oldest due first, at most ``cap``, and
    how many overflowed to the next session."""
    due = sorted(
        (state for state in states if state.due_date is not None and state.due_date <= today),
        key=lambda state: (state.due_date, state.topic_position),
    )
    return [state.topic_position for state in due[:cap]], max(len(due) - cap, 0)


# ------------------------------------------------------------ the grading


_LETTER = re.compile(r"^\s*\(?([a-f])\)?[.)]?\s*$", re.IGNORECASE)


# ADR 0021 decision 8. How a spoken option letter tends to come back from
# speech to text, mapped to the letter. English only, and heuristic by nature.
_SPOKEN_LETTERS = {
    "a": "a", "ay": "a", "eh": "a", "hey": "a",
    "b": "b", "be": "b", "bee": "b",
    "c": "c", "see": "c", "sea": "c", "si": "c",
    "d": "d", "dee": "d", "the": "d",
    "e": "e", "ee": "e",
    "f": "f", "ef": "f", "eff": "f",
}  # fmt: skip
_SPOKEN_PREFIX = re.compile(
    r"^(?:(?:i\s+think\s+)?(?:it'?s|it\s+is|the\s+answer\s+is|answer|option|letter)\s+)+",
    re.IGNORECASE,
)


def normalise_spoken_choice(transcript: str) -> str:
    """ADR 0021 decision 8. "option B.", "It's B." and "bee" become "b".

    Lowercased, punctuation stripped, a leading "option", "answer" or "it's"
    removed, and a spoken letter name mapped to its letter. Anything that is
    not then a single letter is returned cleaned but unmapped, so the existing
    reader can still match an option's full text, and a reply such as "B or
    C" stays ambiguous.
    """
    cleaned = re.sub(r"[^\w\s']", " ", transcript.lower())
    cleaned = " ".join(cleaned.split())
    cleaned = _SPOKEN_PREFIX.sub("", cleaned).strip()
    return _SPOKEN_LETTERS.get(cleaned, cleaned)


def grade_choice(answer: str, options: list[str], answer_key: str) -> GradeBand | None:
    """QE-AC-4. Multiple choice is graded by rule, with no model call.

    Accepts the option's letter in either case, or its full text. Returns
    None when the reply names no option, so the question is asked again
    rather than guessed at.
    """
    letters = "abcdefghijklmnopqrstuvwxyz"[: len(options)]
    key = answer_key.strip().lower()
    chosen: str | None = None
    match = _LETTER.match(answer)
    if match and match.group(1).lower() in letters:
        chosen = match.group(1).lower()
    else:
        normalised = answer.strip().lower().rstrip(".")
        for letter, option in zip(letters, options, strict=False):
            if normalised == option.strip().lower().rstrip("."):
                chosen = letter
    if chosen is None:
        return None
    return GradeBand.CORRECT if chosen == key else GradeBand.WRONG


# Memory-layer M10 and PRD section 7.1. Facts never contain secrets or keys.
_SECRET = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|GOCSPX-[A-Za-z0-9_-]{16,}|m0-[A-Za-z0-9]{16,}|"
    r"\d{6,12}:[A-Za-z0-9_-]{30,}|AKIA[0-9A-Z]{16}|[A-Za-z0-9_\-]{40,})"
)


def redact_secrets(text: str) -> str:
    """Key-shaped strings are replaced before a fact is stored. Anything
    shorter is learner data and is kept, but never logged or emitted."""
    return _SECRET.sub("[redacted]", text)
