"""Structured outputs the researcher asks a model for.

Two, and both are deliberately tiny. The verification policy is score first
with a model only at the margin, so anything that grows these schemas is
probably moving work from the free judge to the paid one.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class RelevanceJudgement(BaseModel):
    """The single escalated judgement a borderline score earns."""

    relevant: bool = Field(description="True only if this page teaches the topic")
    reason: str = Field(max_length=200, description="One short sentence of justification")


class ReformulatedQuery(BaseModel):
    """MR-AC-9. One reformulation after a zero-result query, never two."""

    query: str = Field(min_length=3, max_length=200)
