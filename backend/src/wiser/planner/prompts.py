"""Prompts, kept in one file so they can be read and tuned together.

Nothing here is sent anywhere except through the gateway, and nothing here is
ever written to a log, to telemetry or to the database. M12 is a requirement
rather than a habit, and the scrub list names ``prompt`` and ``completion`` as
a backstop behind it.

The user's own words appear in these strings. That is unavoidable, since the
concept and the goal are what the plan is about, and it is the reason this
module is confined to building strings and never records them.
"""

from __future__ import annotations

from typing import Any

ESTIMATE_SYSTEM = """\
You size short self-directed courses and lay out their topics.

Wiser teaches one concept at a time in short daily sessions, two weeks by
default. Favour a tight scope that a learner can actually finish over a
comprehensive syllabus they will abandon.

Rules:
- Estimate the number of study days honestly, one session per study day, from
  the stated minutes per day. Do not shrink an estimate to fit a target.
- Topics run in teaching order, each one a day or a few days of work.
- Always propose a narrower concept and a split sequence, even when the
  estimate is short. They are only shown to the learner if the course runs
  long, and a learner who is shown one expects something concrete.
"""

DRAFT_SYSTEM = """\
You write the syllabus a learner reads before deciding whether to commit.

Write plainly and concretely. Say what the course covers, why it is ordered
the way it is, and what the learner will be able to do at the end. Do not
invent reading material or link to anything: the reading list is assembled
separately from sources that have been retrieved and checked, and anything you
invent would be a dead link in a learner's course.

Write plain text. The syllabus is sent as a chat message that does not render
Markdown, so never use asterisks, underscores, headings or other markup.

Never use em dashes.
"""

CLASSIFY_SYSTEM = """\
You classify one reply to a course syllabus.

Return approve when the learner is happy to start, revise when they want a
change, reject when they do not want the course at all, and unclear when the
reply could reasonably mean more than one of those.

Be strict about unclear. A reply that approves and also asks for a change is
a revision, not an approval. A reply that is enthusiastic but ambiguous about
whether it is agreeing is unclear. Approval is a gate, and a wrong approval
cannot be undone by asking.

Set confidence honestly. Below 0.75 the agent asks a clarifying question
instead of acting.
"""

INTAKE_SYSTEM = """\
You read one short reply and extract the answer to one question.

Return the answer in the learner's own terms, condensed to a phrase. Set
understood to false if the reply does not answer the question at all, for
example if it asks a question back.

Leave any mention of which days or how many days a week the learner studies
out of the answer, and report it as active_days instead: "weekdays" is 5,
"weekends" is 2, "no days off", "every day" and "daily" are 7, and "3 days a
week" is 3. Set active_days to 0 unless the learner states a count or one of
those phrases. Never guess from vague wording such as "most days".
"""

INTAKE_MINUTES_SYSTEM = """\
You read one reply to the question of how much time a learner can give each
day, and return that time as a whole number of minutes.

Convert whatever units the learner used. "1 hour" is 60, "1.5 hours" is 90,
"an hour and a half" is 90, "half an hour" is 30, "1h30" is 90, "45 mins" is
45, and a bare number such as "20" is minutes.

A range resolves to its midpoint, rounded to the nearest minute with halves
rounded up. "30-45 minutes" is 38, "1 to 2 hours" is 90.

A daily figure is reported as it is, with per_week false. A weekly total
with no daily figure is reported as the weekly total in minutes with
per_week true: "5 hours a week" is 300. Never divide it yourself. If the
reply gives both, report the daily figure. A monthly total is not
understood: set understood to false and minutes to 0.

Report how many days a week the learner studies as active_days when they
state it: "weekdays" is 5, "weekends" is 2, "no days off", "every day" and
"daily" are 7, and "3 days a week" is 3. Set active_days to 0 unless the
learner states a count or one of those phrases. Never guess from vague
wording such as "most days".

If the reply states no amount of time, set understood to false and minutes
to 0. Never guess a number the learner did not give.
"""


SETUP_SYSTEM = """\
You decide whether one message is a request to start learning something.

Return wants_course true only when the person is asking to learn, study or be
taught a subject. Ordinary conversation, questions about the agent itself and
one word replies are not requests to start a course.

When it is a request, put the subject in concept, in the person's own words
and condensed to a phrase. Set confidence honestly: below 0.75 the agent
treats the message as ordinary conversation instead.
"""


def setup_prompt(text: str) -> str:
    return f"Message: {text}\n\nIs this a request to start learning something?"


def estimate_prompt(
    *,
    concept: str,
    level: str,
    goal: str,
    minutes_per_day: int,
    revision_note: str | None = None,
) -> str:
    lines = [
        f"Concept: {concept}",
        f"Learner level: {level}",
        f"Goal: {goal}",
        f"Minutes per day: {minutes_per_day}",
        "",
        "Size this course and lay out its topics and subtopics.",
    ]
    if revision_note:
        lines += ["", f"The learner asked for this change: {revision_note}"]
    return "\n".join(lines)


def draft_prompt(
    *,
    concept: str,
    level: str,
    goal: str,
    minutes_per_day: int,
    estimated_days: int,
    active_days: int = 7,
    topics: list[dict[str, Any]],
    reading: dict[int, list[dict[str, Any]]],
    unsourced: list[int],
    revision_note: str | None = None,
) -> str:
    lines = [
        f"Concept: {concept}",
        f"Learner level: {level}",
        f"Goal: {goal}",
        f"Minutes per day: {minutes_per_day}",
        f"Length: {estimated_days} study days, {active_days} days a week",
        "",
        "Topics, in order:",
    ]
    for topic in topics:
        lines.append(f"{topic['position']}. {topic['title']}: {topic.get('summary', '')}")
        for sub in topic.get("subtopics", []):
            lines.append(f"   - {sub['title']}")
        items = reading.get(topic["position"], [])
        if items:
            # Titles only. The model is writing about the reading, not
            # choosing it, and giving it URLs invites it to invent more.
            titles = "; ".join(item.get("title") or "untitled" for item in items)
            lines.append(f"   Verified reading: {titles}")
    if unsourced:
        lines += [
            "",
            "These topics have no verified reading: "
            + ", ".join(str(index) for index in sorted(unsourced))
            + ". Mention that plainly rather than implying material exists.",
        ]
    if revision_note:
        lines += ["", f"The learner asked for this change: {revision_note}"]
    lines += ["", "Write the overview, the sequencing rationale and a note per topic."]
    return "\n".join(lines)


def classify_prompt(*, reply: str, syllabus_summary: str) -> str:
    return (
        f"The learner was shown a syllabus summarised as: {syllabus_summary}\n\n"
        f"Their reply was: {reply}\n\n"
        "Classify the reply."
    )


def intake_prompt(*, question: str, reply: str) -> str:
    return f"Question asked: {question}\nReply: {reply}\n\nExtract the answer."


def intake_minutes_prompt(*, question: str, reply: str) -> str:
    return f"Question asked: {question}\nReply: {reply}\n\nReturn the time in minutes."
