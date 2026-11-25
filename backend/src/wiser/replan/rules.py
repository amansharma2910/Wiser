"""The re-plan's pure rules: the summary arithmetic and proposal validation.

ADR 0019 decisions 3 and 4, and weekly-replan v2 M2 and M4. Nothing here
reads a database or calls a model, so the bounds that make a model-written
re-plan safe to apply (WR-AC-4, WR-AC-5) are unit-tested exhaustively.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from wiser.planner.state import calendar_days


@dataclass(frozen=True)
class Answer:
    topic_position: int
    band: str
    score: Decimal
    graded_at: datetime


@dataclass(frozen=True)
class Summary:
    completed_this_week: int
    planned_this_week: int
    completed_overall: int
    planned_overall: int
    average_this_week: Decimal | None
    average_last_week: Decimal | None
    weak_topics: list[int]
    missed_this_week: int


def current_weak_topics(
    *,
    answer_rows: list[Any],
    review_rows: list[Any],
    topic_rows: list[Any],
    sessions: list[Any],
    estimated_days: int,
    now: datetime,
    interval_days: int,
) -> list[int]:
    """The weak topics as of now, from rows already read.

    ADR 0022 decision 10: the weekly summary and the dashboard's mastery view
    both call this, so the two can never name different weak topics. Only a
    topic whose last session has closed counts (ADR 0006 parameter 30).
    """
    from wiser.models import LearningStatus
    from wiser.session.state import TopicSpan, topic_last_session

    since = now - timedelta(days=interval_days)
    graded = [
        Answer(r["topic_position"], r["band"], Decimal(r["score"]), r["graded_at"])
        for r in answer_rows
        if r["graded_at"] is not None
    ]
    first_box = {r.topic_position for r in review_rows if r.box == 1 and r.due_date is not None}
    weak = weak_topics(graded, first_box, since=since)
    closed_through = max(
        (s.session_index for s in sessions if s.status is not LearningStatus.OPEN), default=0
    )
    spans = [TopicSpan(row["position"], row["scheduled_day"]) for row in topic_rows]
    taught = {
        span.position
        for span in spans
        if topic_last_session(span.position, spans, estimated_days) <= closed_through
    }
    return [topic for topic in weak if topic in taught]


def weak_topics(answers: list[Answer], first_box: set[int], *, since: datetime) -> list[int]:
    """M2, as configuration settles it: a topic in the first Leitner box, or
    with a majority of wrong or partial answers this week."""
    weak = set(first_box)
    by_topic: dict[int, list[str]] = {}
    for answer in answers:
        if answer.graded_at >= since:
            by_topic.setdefault(answer.topic_position, []).append(answer.band)
    for topic, bands in by_topic.items():
        misses = sum(1 for band in bands if band in {"wrong", "partial"})
        if misses * 2 > len(bands):
            weak.add(topic)
    return sorted(weak)


def average(answers: list[Answer], *, start: datetime, end: datetime) -> Decimal | None:
    scores = [a.score for a in answers if start <= a.graded_at < end]
    if not scores:
        return None
    return sum(scores, Decimal(0)) / len(scores)


@dataclass
class Proposal:
    topics: list[tuple[int, int]]  # (position, scheduled_day) for the remaining topics
    reinforce: list[int]
    estimated_days: int
    explanation: str
    errors: list[str] = field(default_factory=list)


def remaining_topics(spans: dict[int, int], taught_through: int) -> dict[int, int]:
    """Topics whose first study day is still to come. A topic already
    started is taught, and a re-plan never moves it (M4 a)."""
    return {pos: day for pos, day in spans.items() if day > taught_through}


def fitted_end(today: date, remaining_sessions: int, active_days: int) -> date:
    """The end date a re-plan sets: where the remaining sessions finish if
    they run from today, so a re-plan can absorb a slip. Decided by the user
    on 2026-11-24, over deriving it from the original start date, which left
    a learner who had fallen behind just as far behind after any re-plan."""
    return today + timedelta(days=calendar_days(max(remaining_sessions, 0), active_days))


def validate(
    proposal: Proposal,
    *,
    spans: dict[int, int],
    taught_through: int,
    weak: list[int],
    today: date,
    closed: int,
    active_days: int,
    first_end: date,
    max_total_shift_days: int,
) -> list[str]:
    """Every M4 bound, checked in code. An empty list means the proposal may
    be shown. Each error names the rule, which ``replan_discarded`` records."""
    errors: list[str] = []
    remaining = remaining_topics(spans, taught_through)
    proposed = dict(proposal.topics)
    if set(proposed) != set(remaining):
        errors.append("topic_set_changed")
    ordered = [proposed[p] for p in sorted(proposed)]
    if any(b <= a for a, b in itertools.pairwise(ordered)):
        errors.append("topic_order_changed")
    if any(day <= taught_through for day in proposed.values()):
        errors.append("moved_into_taught_days")
    if proposed and max(proposed.values()) > proposal.estimated_days:
        errors.append("topic_after_end")
    if proposal.estimated_days < max(taught_through, 1):
        errors.append("end_before_taught_days")
    if not set(proposal.reinforce) <= set(weak):
        errors.append("reinforced_topic_not_weak")
    end = fitted_end(today, proposal.estimated_days - closed, active_days)
    if end > first_end + timedelta(days=max_total_shift_days):
        errors.append("total_shift_exceeded")
    if not proposal.explanation.strip():
        errors.append("no_explanation")
    return errors
