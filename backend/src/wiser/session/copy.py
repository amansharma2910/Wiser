"""Everything the session engine says. Plain text: Telegram is sent without a
parse mode (fix telegram-plan-markdown), and never an em dash."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from wiser.models import GradeBand, QuestionFormat, QuizQuestion

COMMANDS = (
    "Course commands:\n"
    "/status: where the course stands\n"
    "/pause and /resume: stop and restart check-ins\n"
    "/later: move today's check-in later\n"
    "/skip: skip today's session\n"
    "/memory and /forget: what I remember about you\n"
    "/dispute: disagree with the last grade\n"
    "/endcourse: end this course for good\n"
    "You can also ask me a question about the topic at any time."
)

NOT_READY = "No rush. Reply ready when you want to start."
GRADING_IN_PROGRESS = "Feedback on your last answer is on its way."
CHATTER = "Noted. Reply ready at the check-in, or ask me a question about the topic."
PAUSED_CHECKIN = "The course is paused, so there is nothing to start. Send /resume to carry on."
NOTHING_TO_SNOOZE = "There is no check-in waiting to move. The next one comes as scheduled."
NOTHING_TO_SKIP = "There is no session open to skip."
NOT_PAUSED = "The course is not paused."
ALREADY_PAUSED = "The course is already paused. Send /resume to carry on."
NOTHING_TO_DISPUTE = "There is no grade to dispute yet."
END_CANCELLED = "Good, the course carries on."
PREFERENCE_NOTED = "Noted. I will keep that in mind for the lessons and questions."
NO_MEMORY = "I do not remember anything about you yet."
UNREADABLE_CHOICE = "Reply with the letter of one option, for example b."
# ADR 0021 decision 8. A spoken choice that names no single option is not
# graded and does not use up the one re-ask.
SPOKEN_CHOICE_UNCLEAR = (
    "I did not catch which option you meant. Say just the letter again, or type it."
)
GRADING_DELAYED = (
    "I could not grade that just now. Your answer is saved, and I will send the feedback "
    "as soon as I can."
)
CALENDAR_RECONNECT = (
    "I cannot read your calendar any more, so check-ins are using the fixed time for now. "
    "Reconnect it from the settings page of your Wiser dashboard."
)


def one_course_at_a_time(concept: str) -> str:
    return (
        f"{concept} is still running, and Wiser runs one course at a time. Finish it, or send "
        "/endcourse to end it, before starting another."
    )


def checkin(*, index: int, total: int, topic: str, minutes: int, recap: str | None = None) -> str:
    lead = f"{recap}\n\n" if recap else ""
    return (
        f"{lead}Day {index} of {total}: {topic}. About {minutes} minutes. Reply ready when you are."
    )


def recap_line(*, topic: str, step: str) -> str:
    return f"Picking up where you left off on {topic}: {step}."


def lesson(*, body: str, sources: list[tuple[str, str]], grounded: bool) -> str:
    parts = [body.strip()]
    if grounded and sources:
        parts.append("\n".join(f"Read: {title}\n{url}" for title, url in sources))
    elif not grounded:
        parts.append(
            "This lesson is not drawn from a verified source: I found no reading I could check "
            "for this topic."
        )
    return "\n\n".join(parts)


def question(item: QuizQuestion, *, number: int, total: int) -> str:
    label = "Review question" if item.is_review else "Question"
    header = f"{label} {number} of {total}."
    if item.format is QuestionFormat.MULTIPLE_CHOICE and item.options:
        letters = "abcdefghijklmnopqrstuvwxyz"
        options = "\n".join(
            f"{letters[index]}) {option}" for index, option in enumerate(item.options)
        )
        return f"{header}\n\n{item.prompt}\n\n{options}\n\nReply with a letter."
    return f"{header}\n\n{item.prompt}"


_VERDICT = {
    GradeBand.CORRECT: "Correct.",
    GradeBand.PARTIAL: "Partly correct.",
    GradeBand.WRONG: "Not quite.",
}


def feedback(*, band: GradeBand, text: str | None, reference: str) -> str:
    body = (text or "").strip() or reference.strip()
    return f"{_VERDICT[band]} {body}".strip()


def non_answer_feedback(reference: str) -> str:
    return f"That is fine. Here is the idea: {reference.strip()}"


def session_closed(
    *,
    index: int,
    total: int,
    score: Decimal,
    asked: int,
    next_at: datetime | None,
    projected: date,
    approved: date,
) -> str:
    when = (
        f"Next check-in: {next_at.strftime('%A %d %B at %H:%M')}."
        if next_at
        else "That was the last planned session."
    )
    slip = (
        f" At this pace the course ends on {projected.isoformat()}, after the planned "
        f"{approved.isoformat()}."
        if projected > approved
        else ""
    )
    return f"Session {index} of {total} done: {score:g} of {asked}. {when}{slip}"


def course_completed(
    *, concept: str, completed: int, planned: int, average: Decimal | None, standings: list[str]
) -> str:
    average_line = (
        f"Average score: {average:.0%}." if average is not None else "No answers were graded."
    )
    lines = [
        f"That is the end of {concept}. You completed {completed} of {planned} sessions.",
        average_line,
    ]
    if standings:
        lines += ["", "Where each topic stands:", *standings]
    return "\n".join(lines)


def status(
    *,
    concept: str,
    study_day: int,
    total: int,
    open_session: str | None,
    next_at: datetime | None,
    projected: date,
    approved: date,
    paused: bool,
) -> str:
    lines = [f"{concept}: study day {study_day} of {total}."]
    if paused:
        lines.append("The course is paused. Send /resume to carry on.")
    lines.append(f"Open session: {open_session}." if open_session else "No session is open.")
    if next_at and not paused:
        lines.append(f"Next check-in: {next_at.strftime('%A %d %B at %H:%M')}.")
    lines.append(f"Projected end: {projected.isoformat()} (approved end: {approved.isoformat()}).")
    return "\n".join(lines)


def paused() -> str:
    return "Paused. No check-ins will arrive until you send /resume. Anything open stays open."


def resumed(next_at: datetime | None, *, ceiling: Decimal | None = None) -> str:
    raised = f" The running budget is now {ceiling} USD." if ceiling is not None else ""
    when = (
        f" Next check-in: {next_at.strftime('%A %d %B at %H:%M')}."
        if next_at
        else " Your open session is waiting for you."
    )
    return f"Resumed.{raised}{when}"


def paused_for_spend(*, spend: Decimal, ceiling: Decimal) -> str:
    return (
        f"I have paused the course: it has reached its running budget of {ceiling} USD at "
        f"{spend} USD. Nothing is lost. Send /resume to carry on with a raised budget."
    )


def snoozed(at: datetime) -> str:
    return f"Moved. I will check in again {at.strftime('%A at %H:%M')}."


def skipped(next_at: datetime | None) -> str:
    when = f" Next check-in: {next_at.strftime('%A %d %B at %H:%M')}." if next_at else ""
    return f"Skipped. That session counts as not completed.{when}"


def end_confirm(*, concept: str, completed: int, planned: int, minutes: int) -> str:
    return (
        f"This ends {concept} for good: {completed} of {planned} sessions done, and no more "
        f"check-ins. Reply yes within {minutes} minutes to end it, or anything else to keep going."
    )


def course_ended(*, concept: str, completed: int, planned: int) -> str:
    return (
        f"{concept} is ended. You completed {completed} of {planned} sessions. Your course file "
        "keeps everything so far. Send /setup to start a new course whenever you like."
    )


NOTHING_TO_END = "There is no course running, so there is nothing to end."


def memory_list(facts: list[tuple[int, str, str]]) -> str:
    if not facts:
        return NO_MEMORY
    names = {
        "misconception": "Something to revisit",
        "worked_explanation": "An explanation that worked",
        "preference": "Your preference",
    }
    lines = ["What I remember about you:"]
    lines += [f"{fact_id}. {names.get(kind, kind)}: {text}" for fact_id, kind, text in facts]
    lines.append("Send /forget followed by a number to remove one.")
    return "\n".join(lines)


def forgot(found: bool) -> str:
    return "Forgotten." if found else "I could not find that. Send /memory to see the numbers."


def disputed() -> str:
    return "Noted. Your disagreement is saved next to the grade, which helps me grade better."


def freeform(*, answer: str, grounded: bool) -> str:
    if grounded:
        return answer.strip()
    return f"{answer.strip()}\n\nThis answer is not from a verified source."
