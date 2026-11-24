"""``wiser dev-seed-progress``: a dev-only aid that fakes a week of sessions.

Weekly-replan QA, decided by the user on 2026-11-24. A weekly message needs a
week of session history, and the compressed course used for Phase 3 testing
ends first; jumping the clock a week would fire every check-in and nudge in
between. This marks a course's next n sessions completed, with one graded
answer each in the given band, on the n days before today, and back-dates
the course's approval to match, so the weekly message falls due at once.

It writes through the same domain ops real sessions use, so the summary reads
seeded data exactly as it reads real data. Like the clock offset, it refuses
to run in production (WR-AC-19) and logs CRITICAL when it runs.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

from wiser.config import Settings
from wiser.db import Database
from wiser.logging import get_logger
from wiser.models import BAND_SCORES, DomainOp, DomainWrite, GradeBand
from wiser.planner.state import study_day_date
from wiser.repository import (
    apply_domain_write,
    course_topics,
    learning_sessions,
    live_course,
    session_questions,
)
from wiser.session.state import TopicSpan, session_topic

log = get_logger(__name__)


class SeedRefusedError(RuntimeError):
    """The seed aid never runs against production."""


async def seed_progress(
    db: Database,
    settings: Settings,
    *,
    now: datetime,
    sessions: int,
    band: str,
    course_id: int | None = None,
) -> dict:
    if settings.is_production:
        raise SeedRefusedError("wiser dev-seed-progress refuses to run in production")
    log.critical(
        "DEV SEED: marking sessions completed with fabricated answers. Development only.",
        extra={"sessions": sessions, "band": band},
    )
    grade = GradeBand(band)
    tz = settings.tz
    async with db.transaction() as conn:
        course = await live_course(conn)
        if course is None or (course_id is not None and course.id != course_id):
            raise SeedRefusedError("no live course with that id")
        topics = await course_topics(conn, course.id)
        spans = [TopicSpan(row["position"], row["scheduled_day"]) for row in topics]
        existing = await learning_sessions(conn, course.id)
        if any(s.status.value == "open" for s in existing):
            raise SeedRefusedError("close the open session before seeding")
        first = max((s.session_index for s in existing), default=0) + 1
        count = min(sessions, course.estimated_days - first + 1)
        today = now.astimezone(tz).date()
        start = today - timedelta(days=count)
        shift = course.start_date - start
        # Back-date the course so its days line up with the seeded sessions.
        # The study days move to line up with the seeded sessions; approval
        # moves to exactly one week ago, so the weekly message is due now.
        week = timedelta(days=settings.replan_interval_days)
        await conn.execute(
            """
            update courses
            set start_date = start_date - $2::interval,
                estimated_end_date = estimated_end_date - $2::interval,
                first_end_date = first_end_date - $2::interval,
                approved_at = $3::timestamptz - $4::interval,
                next_weekly_at = $3::timestamptz
            where id = $1
            """,
            course.id,
            shift,
            now,
            week,
        )
        await conn.execute(
            """
            update timers set status = 'cancelled', fired_at = $2
            where status = 'pending' and kind in ('session', 'nudge', 'replan')
              and (payload ->> 'course_id')::bigint = $1
            """,
            course.id,
            now,
        )
        for offset in range(count):
            index = first + offset
            day = start + timedelta(days=offset)
            at = datetime.combine(day, time(19, 0), tzinfo=tz)
            topic = session_topic(index, spans)
            planned = study_day_date(
                start, index, study_days=course.estimated_days, active_days=course.active_days
            )
            for write in (
                DomainWrite(
                    op=DomainOp.OPEN_LEARNING_SESSION,
                    payload={
                        "course_id": course.id,
                        "session_index": index,
                        "topic_position": topic,
                        "planned_date": planned.isoformat(),
                        "first_delivered_at": at.isoformat(),
                        "slot_source": "fixed",
                        "data": {"seeded": True},
                    },
                ),
                DomainWrite(
                    op=DomainOp.SAVE_LEARNING_SESSION,
                    payload={
                        "course_id": course.id,
                        "session_index": index,
                        "status": "completed",
                        "step": "closed",
                        "started_at": at.isoformat(),
                        "closed_at": (at + timedelta(minutes=30)).isoformat(),
                        "missed": False,
                        "data": {"seeded": True},
                        "last_progress_at": (at + timedelta(minutes=30)).isoformat(),
                    },
                ),
            ):
                await apply_domain_write(conn, write, now=at)
            session_id = await conn.fetchval(
                "select id from learning_sessions where course_id = $1 and session_index = $2",
                course.id,
                index,
            )
            await apply_domain_write(
                conn,
                DomainWrite(
                    op=DomainOp.SAVE_QUESTIONS,
                    payload={
                        "session_id": session_id,
                        "questions": [
                            {
                                "position": 1,
                                "topic_position": topic,
                                "format": "explain_back",
                                "is_review": False,
                                "prompt": "Seeded question.",
                                "options": None,
                                "answer_key": "Seeded answer.",
                                "rubric": ["one", "two"],
                                "reference": "Seeded reference.",
                                "grounded": False,
                                "source_item_id": None,
                            }
                        ],
                    },
                ),
                now=at,
            )
            question = (await session_questions(conn, session_id))[0]
            answered = at + timedelta(minutes=20)
            await apply_domain_write(
                conn,
                DomainWrite(
                    op=DomainOp.SAVE_ANSWER,
                    payload={
                        "question_id": question.id,
                        "answer": "Seeded answer.",
                        "inbound_at": answered.isoformat(),
                        "messages_joined": 1,
                    },
                ),
                now=answered,
            )
            score: Decimal = BAND_SCORES[grade]
            await apply_domain_write(
                conn,
                DomainWrite(
                    op=DomainOp.SAVE_GRADE,
                    payload={
                        "question_id": question.id,
                        "band": grade.value,
                        "score": str(score),
                        "feedback": "Seeded feedback.",
                        "graded_via": "rule",
                        "grading_attempts": 0,
                        "study_day": index,
                        "study_week": (index - 1) // max(course.active_days, 1) + 1,
                    },
                ),
                now=answered,
            )
        weekly = await conn.fetchval("select next_weekly_at from courses where id = $1", course.id)
        due = max(weekly, now)
        await conn.execute(
            """
            insert into timers (kind, payload, due_at, status, created_at)
            values ('replan', $1, $2, 'pending', $3)
            """,
            {"course_id": course.id, "purpose": "weekly", "due": weekly.isoformat()},
            due,
            now,
        )
        next_index = first + count
        if next_index <= course.estimated_days:
            await conn.execute(
                """
                insert into timers (kind, payload, due_at, status, created_at)
                values ('session', $1, $2, 'pending', $3)
                """,
                {
                    "course_id": course.id,
                    "purpose": "checkin",
                    "session_index": next_index,
                    "planned_at": (due + timedelta(hours=1)).isoformat(),
                    "slot_source": "fixed",
                },
                due + timedelta(hours=1),
                now,
            )
    return {"course_id": course.id, "seeded": count, "weekly_due": due.isoformat()}
