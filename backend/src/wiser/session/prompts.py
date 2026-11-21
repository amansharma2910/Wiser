"""Prompts for the session machine. Never logged or emitted (ADR 0008).

Grounding is the rule throughout: lessons, questions and reviews are written
from the topic's stored extract when one exists (PRD section 5.2, QE-AC-2),
and a truncated extract is used as stored, never refetched (session-engine
M4).
"""

from __future__ import annotations

from typing import Any

PLAIN_TEXT = (
    "Write plain text. The learner reads this as a chat message that does not render "
    "Markdown, so never use asterisks, underscores, headings or other markup. "
    "Never use em dashes."
)

LESSON_SYSTEM = f"""\
You write the short lesson at the start of one study session.

When reading is provided, teach from it: a primer of a few short paragraphs
that prepares the learner to read the source and answer questions on it. Do
not introduce claims the reading does not support. When no reading is
provided, write a short lesson from general knowledge; the learner is told it
is not drawn from a verified source.

Use what is known about the learner: address listed misconceptions directly
and follow stated preferences.

{PLAIN_TEXT}
"""

QUESTIONS_SYSTEM = f"""\
You write quiz questions for one study session.

Write exactly three new questions on the session's topic, one of each format,
in this order: multiple_choice, explain_back, applied. Then write one review
question for each review topic listed, in the format given for it.

Rules:
- When reading is provided for a topic, every question on it must be
  answerable from that reading alone. When the reading is marked truncated,
  use only the text shown.
- multiple_choice: 3 to 5 options, exactly one correct, answer_key is the
  correct option's letter (a, b, c...), rubric empty.
- explain_back and applied: rubric of 2 to 4 short expected points, and an
  answer_key that is a model answer. Partial credit means some but not all
  points, so make each point independently checkable.
- reference: a two or three sentence explanation the learner sees after
  answering.
- Target what the learner is known to misunderstand when it is relevant.

{PLAIN_TEXT}
"""

GRADING_SYSTEM = f"""\
You grade one free-text answer against a rubric.

Bands: correct when every rubric point is met, partial when at least one but
not all are met, wrong when none are. Judge meaning, not wording. Do not
reward an answer for length.

Feedback: say what was right, what was missing, and a short explanation, in
plain language, addressed to the learner.

misconception: if the answer shows a specific mistaken idea, state it in one
sentence; otherwise empty. worked_explanation: if your explanation would help
next time, state the key idea in one sentence; otherwise empty.

{PLAIN_TEXT}
"""

FREEFORM_SYSTEM = f"""\
You answer one question a learner asked about their course topic.

Answer from the reading provided. If the reading does not cover the question,
answer briefly from general knowledge and set grounded to false; the learner
is told the answer is not from a verified source. Keep it short.

{PLAIN_TEXT}
"""


def _reading(items: list[dict[str, Any]]) -> list[str]:
    if not items:
        return ["No verified reading exists for this topic."]
    lines: list[str] = []
    for index, item in enumerate(items, start=1):
        marker = " (truncated: use only the text shown)" if item.get("extract_truncated") else ""
        lines += [
            f"Reading {index}: {item.get('title') or 'untitled'}{marker}",
            item["extract"],
            "",
        ]
    return lines


def _memory(facts: list[str]) -> list[str]:
    if not facts:
        return []
    return ["", "What is known about the learner:", *[f"- {fact}" for fact in facts]]


def lesson_prompt(
    *,
    concept: str,
    topic: str,
    subtopics: list[str],
    level: str,
    minutes: int,
    reading: list[dict[str, Any]],
    facts: list[str],
) -> str:
    lines = [
        f"Course: {concept}",
        f"Learner level: {level}",
        f"Today's topic: {topic}",
        f"Today's subtopics: {', '.join(subtopics) or 'the topic as a whole'}",
        f"Time available: about {minutes} minutes including questions",
        "",
        *_reading(reading),
        *_memory(facts),
        "",
        "Write the lesson.",
    ]
    return "\n".join(lines)


def questions_prompt(
    *,
    concept: str,
    topic_position: int,
    topic: str,
    reading: list[dict[str, Any]],
    reviews: list[dict[str, Any]],
    facts: list[str],
) -> str:
    lines = [
        f"Course: {concept}",
        f"Session topic {topic_position}: {topic}",
        "",
        *_reading(reading),
    ]
    for review in reviews:
        lines += [
            "",
            f"Review topic {review['topic_position']}: {review['title']} "
            f"(format: {review['format']})",
            *_reading(review["reading"]),
        ]
    lines += [*_memory(facts), "", "Write the questions."]
    return "\n".join(lines)


def grading_prompt(*, question: str, rubric: list[str], model_answer: str, answer: str) -> str:
    points = "\n".join(f"{index}. {point}" for index, point in enumerate(rubric, start=1))
    return (
        f"Question: {question}\n\nRubric points:\n{points}\n\nModel answer: {model_answer}\n\n"
        f"The learner's answer: {answer}\n\nGrade it."
    )


def freeform_prompt(*, topic: str, question: str, reading: list[dict[str, Any]]) -> str:
    return "\n".join(
        [f"Topic: {topic}", "", *_reading(reading), "", f"The learner asks: {question}"]
    )
