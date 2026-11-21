"""Structured outputs for the session machine's model calls.

Each is validated by the gateway (model-gateway M1) and checked again in code
where the plan sets a rule the schema cannot express, such as one question
per format (QE-AC-1) or a rubric of 2 to 4 points (ADR 0006 parameter 32).
A result that fails those checks is treated as a failed step and retried,
never stored.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class LessonDraft(BaseModel):
    """Session-engine M4. A short primer written from the stored reading."""

    lesson: str = Field(min_length=1, max_length=3500)


class WrittenQuestion(BaseModel):
    format: Literal["multiple_choice", "explain_back", "applied"]
    topic_position: int = Field(ge=1)
    is_review: bool
    prompt: str = Field(min_length=1, max_length=1000)
    options: list[str] = Field(
        default_factory=list, max_length=6, description="Multiple choice only, else empty"
    )
    answer_key: str = Field(
        min_length=1,
        max_length=1000,
        description="The correct option's letter for multiple choice, else a model answer",
    )
    rubric: list[str] = Field(
        default_factory=list,
        max_length=4,
        description="2 to 4 expected points for free text, empty for multiple choice",
    )
    reference: str = Field(
        min_length=1, max_length=800, description="A short explanation shown after grading"
    )


class QuestionSet(BaseModel):
    """Quiz-engine M2. Today's three questions and the due reviews, written in
    one call (ADR 0006 parameter 32)."""

    questions: list[WrittenQuestion] = Field(min_length=1, max_length=6)


class GradeResult(BaseModel):
    """Quiz-engine M5. The band, feedback, and the two memory fields the
    grader returns anyway, so extraction costs no extra call (ADR 0013)."""

    band: Literal["correct", "partial", "wrong"]
    feedback: str = Field(min_length=1, max_length=900)
    misconception: str = Field(
        default="", max_length=300, description="The mistaken idea, empty if none"
    )
    worked_explanation: str = Field(
        default="", max_length=300, description="An explanation that worked, empty if none"
    )


class FreeformAnswer(BaseModel):
    """Session-engine M12. An answer from the stored reading, or a plain note
    that no verified source covers it."""

    answer: str = Field(min_length=1, max_length=2000)
    grounded: bool = Field(description="True only if the answer comes from the reading given")
