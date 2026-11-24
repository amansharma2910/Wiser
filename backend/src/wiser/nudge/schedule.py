"""The one nudge function the session engine calls (ADR 0018 decision 3).

When a check-in is delivered, when the learner makes progress, and when a
course resumes, the session engine cancels the course's ``nudge`` timers and
sets one for the policy's first decision, in the same commit. Everything after
that first timer belongs to the nudge owner.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from wiser.config import Settings
from wiser.models import DomainOp, DomainWrite, LearningSession, TimerRequest
from wiser.nudge.policy import get_policy

NUDGE_TIMER_KIND = "nudge"


def stall_key(anchor_at: datetime) -> str:
    """A stall is its session and the instant it began. Deterministic, so a
    retried run writes the same log rows once."""
    return anchor_at.isoformat()


def disarm(course_id: int) -> DomainWrite:
    return DomainWrite(
        op=DomainOp.CANCEL_TIMERS, payload={"course_id": course_id, "kind": NUDGE_TIMER_KIND}
    )


def arm(session: LearningSession, *, settings: Settings) -> tuple[DomainWrite, TimerRequest]:
    """Cancel the course's nudge timers and set nudge 1 of a fresh stall."""
    policy = get_policy(settings.nudge_policy_id)
    anchor = session.anchor_at
    due = policy.due(
        1,
        anchor_at=anchor,
        tz=settings.tz,
        first_delay=timedelta(hours=settings.nudge_first_delay_hours),
    )
    timer = TimerRequest(
        kind=NUDGE_TIMER_KIND,
        due_at=due.at or anchor,
        payload={
            "course_id": session.course_id,
            "session_index": session.session_index,
            "anchor_at": anchor.isoformat(),
            "purpose": "level",
            "level": 1,
        },
    )
    return disarm(session.course_id), timer
