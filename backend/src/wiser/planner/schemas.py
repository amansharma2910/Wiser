"""Structured outputs the planner asks a model for.

M14: nothing unvalidated reaches Postgres or the markdown file, so every
model result the planner persists is described here first and validated by the
gateway before the planner ever sees it.

The bounds are in the schema rather than in the prompt on purpose. The QA
edge case is explicit: "the model proposes a topic count that makes the course
absurd, one topic or fifty" must be bounded before it reaches the user, and a
schema the provider enforces is a stronger guarantee than a sentence in a
prompt that a model is free to ignore.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# A two week course of short daily sessions is the PRD positioning, so three
# topics is the fewest that is worth calling a course and twelve is the most
# that can be covered in the length the warning threshold allows.
MIN_TOPICS = 3
MAX_TOPICS = 12
MIN_SUBTOPICS = 2
MAX_SUBTOPICS = 6


class SubtopicDraft(BaseModel):
    title: str = Field(min_length=3, max_length=120)


class TopicDraft(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    summary: str = Field(min_length=10, max_length=400)
    subtopics: list[SubtopicDraft] = Field(min_length=MIN_SUBTOPICS, max_length=MAX_SUBTOPICS)


class CourseEstimate(BaseModel):
    """The sizing call, and the two escape routes the warning offers.

    The narrower concept and the split sequence are always returned, not only
    when the estimate is long. One call that carries both is cheaper than
    three calls, and M5 requires narrowing to produce "a concrete narrower
    concept" rather than an invitation to try again.
    """

    estimated_days: int = Field(ge=1, le=180)
    rationale: str = Field(min_length=10, max_length=600)
    topics: list[TopicDraft] = Field(min_length=MIN_TOPICS, max_length=MAX_TOPICS)
    narrower_concept: str = Field(min_length=3, max_length=200)
    split_sequence: list[str] = Field(min_length=2, max_length=5)


class TopicNote(BaseModel):
    position: int = Field(ge=1, le=MAX_TOPICS)
    rationale: str = Field(min_length=10, max_length=400)


class SyllabusDraft(BaseModel):
    """The narrative half of the course, which lives in markdown.

    Nothing here is queried or branched on, which is exactly the test ADR 0010
    sets for what belongs in the file rather than in Postgres.
    """

    overview: str = Field(min_length=20, max_length=1200)
    sequencing_rationale: str = Field(min_length=20, max_length=1200)
    topic_notes: list[TopicNote] = Field(min_length=1, max_length=MAX_TOPICS)
    closing: str = Field(min_length=10, max_length=400)


class ReplyClassification(BaseModel):
    """M7. What a non-command reply to the syllabus meant.

    ``unclear`` is a real answer. The planner asks a clarifying question
    rather than guessing, because approval is the gate the whole phase is
    built around and a guessed approval is the one failure that cannot be
    undone by asking.
    """

    intent: Literal["approve", "revise", "reject", "unclear"]
    confidence: float = Field(ge=0.0, le=1.0)
    revision_request: str = Field(
        max_length=500, description="What to change, empty unless the intent is revise"
    )


class IntakeAnswer(BaseModel):
    """One intake field, read out of a reply that may be a sentence.

    ``active_days`` rides along because a reply to any question may say how
    many days a week the learner studies (course-planner v2 M17). Zero for
    not stated, like ``IntakeMinutes.minutes``; defaulted so a scripted reply
    written before v2 still validates; and bounded below only, so the fake
    model synthesises 0 and a count above 7 is ignored in code rather than
    reasked.
    """

    value: str = Field(min_length=1, max_length=300)
    understood: bool = Field(description="False if the reply did not answer the question")
    active_days: int = Field(
        default=0, ge=0, description="Days a week the learner says they study, 0 if not stated"
    )


class IntakeMinutes(BaseModel):
    """The daily time a learner can give, read out of whatever they wrote.

    Unbounded on purpose. An out of range number is answered by asking again
    in the planner's own words, not by a schema violation and a reask. Zero
    rather than null for "not stated", so the schema has no nullable field
    for a strict provider to object to.
    """

    minutes: int = Field(
        description="Time in whole minutes as stated, per day or per week, 0 if not stated"
    )
    understood: bool = Field(description="False if the reply did not state an amount of time")
    per_week: bool = Field(
        default=False, description="True if minutes is a weekly total rather than a daily figure"
    )
    active_days: int = Field(
        default=0, ge=0, description="Days a week the learner says they study, 0 if not stated"
    )


class SetupIntent(BaseModel):
    """Open question 4. Does this message mean "start a course"?

    Only reached when no setup conversation is open and no course is running,
    so the cost is one short call on a message that would otherwise have been
    echoed. A command skips this entirely.
    """

    wants_course: bool
    concept: str = Field(max_length=200, description="What to learn, empty if unclear")
    confidence: float = Field(ge=0.0, le=1.0)
