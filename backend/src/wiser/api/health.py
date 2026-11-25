"""The one health reader (dashboard S1, search-fallback S2).

The operator's ``/health`` view and the dashboard's health strip read the
same rows through this module, so the two cannot disagree about whether the
agent is healthy. It reads Postgres directly and caches nothing, for the
reason the app module gives.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from wiser.api.watchdog import SchedulerStatus
from wiser.db import Database
from wiser.models import CourseStatus, SessionStatus
from wiser.repository import (
    get_state,
    health_counts,
    last_successful_run,
    live_course,
    open_planner_session,
    scope_spend,
    search_counts,
)
from wiser.state_keys import WEBHOOK_HEALTH

# Search-fallback S2: the counter's window.
SEARCH_WINDOW = timedelta(hours=24)


@dataclass
class HealthReading:
    counts: dict[str, int]
    last_run: Any
    webhook: dict[str, Any] | None
    course: Any
    session: Any
    course_spend: Any
    searches: dict[str, int]


async def read_health(db: Database, *, now: datetime) -> HealthReading:
    async with db.acquire() as conn:
        counts = await health_counts(conn, now=now)
        last_run = await last_successful_run(conn)
        webhook = await get_state(conn, WEBHOOK_HEALTH)
        course = await live_course(conn)
        session = await open_planner_session(conn)
        spend = await scope_spend(conn, course.budget_scope) if course else None
        searches = await search_counts(conn, since=now - SEARCH_WINDOW)
    return HealthReading(counts, last_run, webhook, course, session, spend, searches)


def degraded(reading: HealthReading, scheduler: SchedulerStatus | None) -> bool:
    return bool(
        (scheduler is not None and scheduler.stalled)
        or reading.counts["dead_events"] > 0
        or reading.counts["dead_messages"] > 0
        or (reading.webhook or {}).get("healthy") is False
        # A course paused on its ceiling is waiting on a person, and it is
        # invisible anywhere else an operator looks.
        or (reading.session is not None and reading.session.status is SessionStatus.PAUSED)
    )


def search_block(reading: HealthReading) -> dict[str, Any]:
    return {"window_hours": int(SEARCH_WINDOW.total_seconds() // 3600), **reading.searches}


def last_run_age(reading: HealthReading, now: datetime) -> float | None:
    if reading.last_run is None or reading.last_run["finished_at"] is None:
        return None
    return round((now - reading.last_run["finished_at"]).total_seconds(), 1)


def strip(
    reading: HealthReading,
    *,
    scheduler: SchedulerStatus | None,
    transport: str,
    now: datetime,
) -> dict[str, Any]:
    """Dashboard S1. What the learner needs at a glance and nothing more:
    when Wiser last finished work, whether messages are reaching it, and
    whether the course is paused and why."""
    course, session = reading.course, reading.session
    paused_reason = None
    if course is not None and course.status is CourseStatus.PAUSED:
        paused_reason = course.paused_reason or "paused"
    elif session is not None and session.status is SessionStatus.PAUSED:
        paused_reason = session.paused_reason or "paused"
    webhook = reading.webhook or {}
    if transport == "webhook":
        inbound = {"transport": "webhook", "healthy": webhook.get("healthy")}
    else:
        # Long polling has no external health signal; a stalled scheduler or
        # an old last run is what shows trouble.
        inbound = {"transport": transport, "healthy": None}
    return {
        "status": "degraded" if degraded(reading, scheduler) else "ok",
        "last_run": reading.last_run["finished_at"].isoformat()
        if reading.last_run and reading.last_run["finished_at"]
        else None,
        "last_run_age_s": last_run_age(reading, now),
        "inbound": inbound,
        "scheduler_stalled": scheduler.stalled if scheduler is not None else None,
        "paused": paused_reason is not None,
        "paused_reason": paused_reason,
        "searches": search_block(reading),
    }
