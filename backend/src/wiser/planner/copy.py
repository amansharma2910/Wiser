"""Everything the planner says to the user.

Collected in one module so the voice stays consistent and so a change of
wording is a change to one file rather than a search through the step machine.
Keeping it out of service.py also keeps the step logic readable, which matters
because that file is where the correctness lives.

Two rules hold throughout. Nothing here is ever logged or emitted as
telemetry, because these strings carry the user's own concept and goal. And
nothing here uses an em dash.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from wiser.models import PlannerSession, PlannerStep
from wiser.planner.state import (
    MAX_MINUTES,
    MIN_MINUTES,
    calendar_days,
    study_day_date,
    weeks_of,
)

ALREADY_PLANNING = (
    "There is already a course being set up. Send /status to see where it has got to, "
    "or /cancel to stop it and start again."
)

NOTHING_IN_PROGRESS = (
    "Nothing is being set up right now. Send /setup followed by what you want to learn, "
    "for example: /setup Postgres advisory locks."
)

PLANNING_STARTED = (
    "Thanks. I have what I need. I will size the course, find reading for each topic "
    "and come back with a syllabus. This takes a few minutes, and I will keep you "
    "posted as it goes. You can send me anything else in the meantime."
)

MINUTES_UNCLEAR = (
    f"I did not catch how much time you have each day. Tell me in minutes or hours, "
    f"somewhere between {MIN_MINUTES} minutes and {MAX_MINUTES // 60} hours. "
    "For example: 20 minutes, or 1 hour."
)

LENGTH_CHOICE_UNCLEAR = (
    "I did not catch which way you want to go. Reply with narrow, split or proceed."
)

PROCEEDING_ANYWAY = (
    "Understood, proceeding with the full scope. I have recorded that you chose this "
    "knowing it runs past three weeks."
)

APPROVAL_UNCLEAR = (
    "I am not sure whether that is a yes. Send /approve to start the course as it "
    "stands, or /revise followed by what you would like changed."
)

CLASSIFICATION_FAILED = (
    "I could not read that reply just now. Send /approve to start the course, or "
    "/revise followed by what you would like changed."
)

APPROVED_WORKING = "Approved. Saving the course now."

REVISING = "Understood. Redrafting the syllabus with that change."

PLANNING_FAILED = (
    "Planning failed after several attempts and I have stopped rather than keep "
    "retrying silently. Nothing has been saved. Send /setup to start again."
)

ABANDONED = "Setup cancelled. Nothing was saved. Send /setup whenever you want to start again."

REMINDER = (
    "The syllabus is still waiting on you. Send /approve to start, or /revise followed "
    "by what you would like changed. It expires in a couple of days if I do not hear back."
)

EXPIRED = (
    "The syllabus expired without an answer, so I have closed it rather than leave it "
    "pending. Nothing was saved. Send /setup to start again."
)

NOT_PAUSED = (
    "Nothing is paused at the moment, so there is nothing to resume. "
    "Send /status to see where setup has got to."
)


def intake_question(question: str, *, greeting: bool = False) -> str:
    if greeting:
        return f"Let's set up a course. I need four things, one at a time.\n\n{question}"
    return question


def did_not_understand(question: str) -> str:
    return f"I did not quite follow that. {question}"


def one_course_at_a_time(concept: str) -> str:
    return (
        f"You already have a course running on {concept}. Wiser deliberately runs one "
        "course at a time, so finish or cancel that one before starting another."
    )


def status_line(session: PlannerSession) -> str:
    """S2. Where setup has reached, in plain terms."""
    descriptions = {
        PlannerStep.COLLECT_INTAKE: "collecting what you want to learn",
        PlannerStep.ESTIMATE: "sizing the course and laying out topics",
        PlannerStep.AWAIT_LENGTH_CHOICE: "waiting for you to choose narrow, split or proceed",
        PlannerStep.RESEARCH: "finding and checking reading for each topic",
        PlannerStep.DRAFT: "writing the syllabus",
        PlannerStep.PRESENT: "getting the syllabus ready to send",
        PlannerStep.AWAIT_APPROVAL: "waiting for you to approve or revise the syllabus",
        PlannerStep.COMMIT_COURSE: "saving the course",
        PlannerStep.DONE: "finished",
    }
    where = descriptions.get(session.step, str(session.step))
    lines = [f"Setup status: {where}."]
    if session.step is PlannerStep.RESEARCH:
        topics = (session.data.get("estimate") or {}).get("topics") or []
        index = int(session.data.get("research_index", 1))
        lines.append(f"Topic {min(index, len(topics))} of {len(topics)}.")
    if session.paused_reason == "spend_ceiling":
        lines.append("Paused on the spend ceiling. Send /resume to continue.")
    if session.last_error:
        lines.append("The last step failed and is being retried.")
    return "\n".join(lines)


def working_on_it(session: PlannerSession) -> str:
    return (
        "Still working on the course in the background. "
        f"{status_line(session)}\n\n"
        "Send /status any time for this."
    )


def estimate_done(weeks: int, topic_count: int) -> str:
    return (
        f"Sized it: about {weeks} week{'s' if weeks != 1 else ''}, {topic_count} topics. "
        "Now finding reading for each one."
    )


def research_progress(index: int, total: int) -> str:
    if index >= total:
        return "Reading checked for every topic. Writing the syllabus now."
    return f"Checking reading, topic {index} of {total}."


def length_warning(*, weeks: int, narrower: str, sequence: list[str]) -> str:
    """M5. The warning, with all three routes made concrete."""
    listed = "\n".join(f"{index}. {item}" for index, item in enumerate(sequence, start=1))
    return (
        f"A heads up before I go further. This looks like about {weeks} weeks of work, "
        "and Wiser is built for short courses of around two weeks. Longer than three "
        "weeks and the odds of finishing drop sharply.\n\n"
        "Three ways forward:\n\n"
        f"narrow: do a tighter version instead, specifically {narrower}\n\n"
        "split: break it into a sequence and do the first one now:\n"
        f"{listed}\n\n"
        "proceed: plan the whole thing anyway, and I will note that you chose to\n\n"
        "Reply with narrow, split or proceed."
    )


def narrowed_to(narrowed: str) -> str:
    return f"Narrowing to {narrowed}. Re-sizing the course now."


def split_into(sequence: list[str]) -> str:
    rest = sequence[1:]
    first = sequence[0] if sequence else "the first course"
    if not rest:
        return f"Splitting it up. Planning {first} now."
    listed = ", ".join(rest)
    return (
        f"Splitting it up. Planning {first} now. I have noted the rest as suggestions "
        f"rather than scheduling them: {listed}."
    )


def revision_cap_reached(cap: int) -> str:
    return (
        f"That is {cap} revisions, which is as far as I go before we are going in "
        "circles. Send /approve to start with the syllabus as it stands, or /cancel "
        "and we can begin again from a different angle."
    )


def syllabus(
    *,
    concept: str,
    days: int,
    minutes_per_day: int,
    overview: str,
    active_days: int = 7,
    start: date | None = None,
    topics: list[dict[str, Any]],
    notes: dict[int, str],
    reading: dict[int, list[dict[str, Any]]],
    unsourced: list[int],
    closing: str,
    version: int,
) -> str:
    """The syllabus as the user sees it.

    Only links the researcher accepted appear here, and any topic without
    material is named rather than quietly left blank. That is M6 and CP-AC-4,
    and it is the one place where being thin is better than looking complete.
    """
    # M6 as amended. The weeks figure is calendar time from M19, and active
    # days sits next to the daily time so the learner can see why the end
    # date is where it is, and /revise it if it is wrong.
    weeks = weeks_of(calendar_days(days, active_days))
    header = [
        concept,
        "",
        f"{weeks} week{'s' if weeks != 1 else ''}, "
        f"{days} study day{'s' if days != 1 else ''}, "
        f"{active_days} day{'s' if active_days != 1 else ''} a week, "
        f"about {minutes_per_day} minutes a day.",
        "",
        overview.strip(),
        "",
        "",
    ]
    body: list[str] = []
    for topic in topics:
        position = topic["position"]
        body.append(
            f"{position}. {topic['title']} ({_topic_start(topic, days, active_days, start)})"
        )
        if topic.get("summary"):
            body.append(topic["summary"].strip())
        note = notes.get(position)
        if note:
            body.append(f"Why here: {note.strip()}")
        subtopics = topic.get("subtopics") or []
        if subtopics:
            body.append("\n".join(f"• {sub['title']}" for sub in subtopics))
        items = reading.get(position, [])
        if items:
            body.append(
                "\n".join(
                    f"  Reading: {item.get('title') or item['url']}\n  {item['url']}"
                    for item in items
                )
            )
        body.append("")

    tail: list[str] = []
    if unsourced:
        named = ", ".join(
            f"{index}. {topics[index - 1]['title']}"
            for index in sorted(unsourced)
            if 0 < index <= len(topics)
        )
        tail += [
            "",
            f"No verified reading yet for: {named}. A link only reaches your reading "
            "list after I have retrieved the page and checked it is about the topic, "
            "so these are empty rather than filled with something unchecked.",
            "",
        ]
    if closing.strip():
        tail += [closing.strip(), ""]
    tail += [
        "",
        "Dates count from approval: the course starts the day after you approve it, "
        "and the confirmation gives the final dates.",
        "",
        f"Syllabus version {version}. Send /approve to start, or /revise "
        "followed by what you would like changed. A plain reply works too.",
    ]
    return "\n".join([*header, *body, *tail])


def _topic_start(topic: dict[str, Any], days: int, active_days: int, start: date | None) -> str:
    """M3 as clarified: the study-day index, and the date it is shown as."""
    index = int(topic["scheduled_day"])
    if start is None:
        return f"day {index}"
    shown = study_day_date(start, index, study_days=days, active_days=active_days)
    return f"study day {index}, {shown.isoformat()}"


def course_created(*, concept: str, start: date, end: date, topic_count: int) -> str:
    return (
        f"Saved. {concept} is set up: {topic_count} topics running from "
        f"{start.isoformat()} to {end.isoformat()}.\n\n"
        "I will send your first check-in shortly with the day and time."
    )


def paused_for_budget(*, spend: Decimal, ceiling: Decimal, step: PlannerStep) -> str:
    """ADR 0008. What was built, what was reached, and what to do about it."""
    return (
        f"I have paused the course: it has reached its spend ceiling of {ceiling} USD "
        f"at {spend} USD. Nothing is lost, and everything built so far is saved.\n\n"
        "Send /resume to carry on with a raised ceiling, and I will pick up from where "
        "I stopped rather than starting over."
    )


def paused_reminder(session: PlannerSession) -> str:
    return (
        "The course is paused on its spend ceiling. Send /resume to carry on from "
        "where it stopped, or /cancel to stop here."
    )


def resumed(ceiling: Decimal | None, step: PlannerStep) -> str:
    limit = f" The ceiling is now {ceiling} USD." if ceiling is not None else ""
    return f"Resuming from where I stopped.{limit}"
