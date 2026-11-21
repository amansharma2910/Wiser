"""A harness for driving the planner through the real worker.

The Phase 2 integration tests assert properties of the step machine, so they
have to run it rather than call its steps directly. Everything here does one
of three things: put a user message in the inbox, turn the crank, or read back
what came out.

Two details that every caller would otherwise repeat.

**The debounce.** M5 makes the worker wait out a debounce window after the
newest pending event before claiming, so a test that injects and immediately
runs claims nothing. ``advance`` moves the manual clock past it.

**One step per run.** ADR 0007 gives a run exactly one planner step, so
reaching an approval gate takes several turns of the crank. ``drive`` keeps
turning until the inbox is empty or a limit is reached, and returns what it
did so a test can assert on the shape of the work rather than on a count it
guessed.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from wiser.clock import ManualClock
from wiser.config import Settings
from wiser.db import Database
from wiser.models import EventKind, NormalisedUpdate, PlannerSession
from wiser.repository import insert_telegram_event, open_planner_session

CHAT_ID = 424242


@dataclass
class DriveReport:
    """What one call to ``drive`` actually did."""

    runs: list[uuid.UUID] = field(default_factory=list)
    cycles: int = 0

    @property
    def run_count(self) -> int:
        return len(self.runs)


async def inject(
    db: Database,
    clock: ManualClock,
    text: str,
    *,
    chat_id: int = CHAT_ID,
    update_id: int | None = None,
) -> int:
    """Put one user message in the inbox, as the transport would."""
    update_id = update_id or int(clock.now().timestamp() * 1000) % 2_000_000_000
    async with db.transaction() as conn:
        event_id = await insert_telegram_event(
            conn,
            NormalisedUpdate(
                update_id=update_id,
                chat_id=chat_id,
                sender_id=chat_id,
                kind=EventKind.TEXT,
                text=text,
                raw={"update_id": update_id},
            ),
            correlation_id=f"test-{update_id}",
            now=clock.now(),
        )
    return event_id


async def drive(
    worker,
    db: Database,
    clock: ManualClock,
    *,
    settings: Settings,
    limit: int = 40,
) -> DriveReport:
    """Turn the crank until nothing is claimable, or the limit is reached."""
    report = DriveReport()
    idle = 0
    for _ in range(limit):
        report.cycles += 1
        clock.advance(seconds=settings.debounce_seconds + 1)
        run_id = await worker.run_once()
        if run_id is None:
            idle += 1
            if idle >= 2:
                return report
            continue
        idle = 0
        report.runs.append(run_id)
    return report


async def session_of(db: Database) -> PlannerSession | None:
    async with db.acquire() as conn:
        return await open_planner_session(conn)


async def any_session(db: Database) -> dict | None:
    """The newest session whatever its status, which an open query misses
    once the conversation has finished or been abandoned."""
    row = await db.fetchrow("select * from planner_sessions order by id desc limit 1")
    return dict(row) if row else None


async def outbox_bodies(db: Database, *, after: int = 0) -> list[str]:
    rows = await db.fetch("select body from outbox where id > $1 order by id", after)
    return [row["body"] for row in rows]


async def last_outbox_id(db: Database) -> int:
    return await db.fetchval("select coalesce(max(id), 0) from outbox")


async def said(db: Database, fragment: str, *, after: int = 0) -> bool:
    return any(fragment.lower() in body.lower() for body in await outbox_bodies(db, after=after))


async def run_durations(db: Database) -> list[int]:
    rows = await db.fetch(
        "select duration_ms from runs where status = 'completed' order by started_at"
    )
    return [row["duration_ms"] for row in rows]


async def handoff_gaps(db: Database) -> list[float]:
    """CP-AC-10. The gap between one run finishing and the next claiming.

    Measured from the ``runs`` table rather than from a stopwatch, because
    that is the record an operator would read and the one the acceptance
    criterion names.
    """
    rows = await db.fetch(
        "select started_at, finished_at from runs where status = 'completed' order by started_at"
    )
    gaps: list[float] = []
    previous: datetime | None = None
    for row in rows:
        if previous is not None:
            gaps.append((row["started_at"] - previous).total_seconds())
        previous = row["finished_at"]
    return gaps


def estimate_payload(
    *,
    days: int = 14,
    topics: int = 3,
    narrower: str = "a tighter version of the same thing",
    sequence: list[str] | None = None,
) -> dict:
    """A scripted CourseEstimate, so a test says what it means in one line."""
    return {
        "estimated_days": days,
        "rationale": "This is how long it takes at the stated pace.",
        "topics": [
            {
                "title": f"Topic {index}",
                "summary": f"What topic {index} covers in a sentence.",
                "subtopics": [
                    {"title": f"Topic {index} part one"},
                    {"title": f"Topic {index} part two"},
                ],
            }
            for index in range(1, topics + 1)
        ],
        "narrower_concept": narrower,
        "split_sequence": sequence or ["The first course", "The second course"],
    }


def draft_payload(*, topics: int = 3, overview: str = "An overview of the course.") -> dict:
    return {
        "overview": overview,
        "sequencing_rationale": "Each topic depends on the one before it.",
        "topic_notes": [
            {"position": index, "rationale": f"Topic {index} belongs here because of order."}
            for index in range(1, topics + 1)
        ],
        "closing": "That is the whole course.",
    }


def classification_payload(
    *, intent: str = "approve", confidence: float = 0.95, request: str = ""
) -> dict:
    return {"intent": intent, "confidence": confidence, "revision_request": request}


def setup_intent_payload(*, wants: bool = True, concept: str = "", confidence: float = 0.9) -> dict:
    return {"wants_course": wants, "concept": concept, "confidence": confidence}


def script_minutes(
    model_client,
    minutes: int = 20,
    *,
    understood: bool = True,
    per_week: bool = False,
    active_days: int = 0,
) -> None:
    """Queue the model's reading of one answer to the minutes question.

    Every minutes answer goes to the model, so any walk through intake needs
    one of these. Unscripted, the fake synthesises understood=False and the
    question is asked again, which shows up as intake never completing.
    """
    from wiser.models import TaskSlot

    model_client.script(
        str(TaskSlot.INTAKE_MINUTES),
        {
            "minutes": minutes,
            "understood": understood,
            "per_week": per_week,
            "active_days": active_days,
        },
    )


def script_extraction(
    model_client, value: str, *, active_days: int = 0, understood: bool = True
) -> None:
    """Queue the model's reading of one non-minutes intake reply.

    Only replies that are long, ask a question, or mention days reach the
    model (ADR 0016 decision 1), so most walks through intake need none.
    """
    from wiser.models import TaskSlot

    model_client.script(
        str(TaskSlot.INTAKE_EXTRACTION),
        {"value": value, "understood": understood, "active_days": active_days},
    )


def script_a_plan(
    model_client,
    *,
    days: int = 14,
    topics: int = 3,
    sequence: list[str] | None = None,
) -> None:
    """Queue the model side of one complete plan.

    Only the estimate and the draft are scripted. Classification is scripted
    per test, because what a reply means is usually the thing under test.
    """
    from wiser.models import TaskSlot

    model_client.script(
        str(TaskSlot.COURSE_ESTIMATE),
        estimate_payload(days=days, topics=topics, sequence=sequence),
    )
    model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload(topics=topics))
