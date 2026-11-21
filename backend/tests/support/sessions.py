"""Harness for the session engine's integration tests.

Built on the planning harness: a course is planned and approved through the
real planner, then the session engine takes over through the router, as it
does in production. Timers are fired the way the scheduler fires them, with
the manual clock moved to each due time.
"""

from __future__ import annotations

from datetime import datetime

from support.planning import draft_payload, drive, estimate_payload, inject, script_minutes
from wiser.models import SearchHit, TaskSlot
from wiser.repository import claim_due_timers, insert_timer_event

TOPIC_EXTRACT = "Advisory locks are application-defined locks. " * 40


async def fire_timers(db, clock) -> int:
    fired = 0
    async with db.transaction() as conn:
        rows = await claim_due_timers(conn, now=clock.now())
        for row in rows:
            await insert_timer_event(
                conn,
                timer_id=row["id"],
                kind=row["kind"],
                payload=row["payload"],
                due_at=row["due_at"],
                correlation_id=row["correlation_id"] or "timer",
                now=clock.now(),
            )
            fired += 1
    return fired


async def pending_timers(db, kind: str = "session", purpose: str | None = None) -> list[dict]:
    rows = await db.fetch(
        "select * from timers where status = 'pending' and kind = $1 order by due_at", kind
    )
    out = [dict(row) for row in rows]
    if purpose is not None:
        out = [row for row in out if row["payload"].get("purpose") == purpose]
    return out


async def next_checkin_at(db) -> datetime:
    timers = await pending_timers(db)
    timers = [t for t in timers if t["payload"].get("purpose") in ("checkin", "reminder")]
    assert timers, "no check-in is scheduled"
    return timers[0]["due_at"]


async def approve_course(
    worker,
    db,
    clock,
    settings,
    model_client,
    search_adapter,
    *,
    days: int = 3,
    topics: int = 3,
    reading: bool = True,
    before_approval=None,
):
    """Plan, approve, and let the session engine schedule the first check-in.

    ``before_approval`` runs once the syllabus is presented, so a test can
    move the clock between planning and approval."""
    model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=days, topics=topics))
    model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload(topics=topics))
    if reading:
        search_adapter.set_default_results(
            [
                SearchHit(
                    url="https://a.example.com/locks",
                    title="Locks explained",
                    score=0.95,
                    text=TOPIC_EXTRACT,
                ),
                SearchHit(
                    url="https://b.example.com/more",
                    title="More on locks",
                    score=0.93,
                    text=TOPIC_EXTRACT,
                ),
            ]
        )
    else:
        search_adapter.set_default_results([])
    script_minutes(model_client, 30)
    await inject(db, clock, "/setup Postgres advisory locks")
    for answer in ("beginner", "ship a feature", "30"):
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, answer)
    await drive(worker, db, clock, settings=settings)
    if before_approval is not None:
        before_approval()
    await inject(db, clock, "/approve")
    await drive(worker, db, clock, settings=settings)
    course = await db.fetchrow("select * from courses")
    assert course is not None, "the course was not approved"
    return course


async def reach_checkin(worker, db, clock, settings) -> None:
    """Move the clock to the next check-in and let it fire."""
    due = await next_checkin_at(db)
    if clock.now() < due:
        clock.set(due)
    await fire_timers(db, clock)
    await drive(worker, db, clock, settings=settings)


def script_lesson(model_client, text: str = "Today: what an advisory lock is.") -> None:
    model_client.script(str(TaskSlot.SESSION_LESSON), {"lesson": text})


def question_set(topic: int, *, reviews: list[int] | None = None) -> dict:
    questions = [
        {
            "format": "multiple_choice",
            "topic_position": topic,
            "is_review": False,
            "prompt": f"Which statement about topic {topic} is true?",
            "options": ["The right one", "A wrong one", "Another wrong one"],
            "answer_key": "a",
            "rubric": [],
            "reference": "The right one is right because the reading says so.",
        },
        {
            "format": "explain_back",
            "topic_position": topic,
            "is_review": False,
            "prompt": f"Explain topic {topic} in your own words.",
            "options": [],
            "answer_key": "A model answer.",
            "rubric": ["names the idea", "says why it matters"],
            "reference": "The idea, and why it matters.",
        },
        {
            "format": "applied",
            "topic_position": topic,
            "is_review": False,
            "prompt": f"Apply topic {topic} to a case.",
            "options": [],
            "answer_key": "A model application.",
            "rubric": ["picks the right tool", "explains the trade-off"],
            "reference": "The tool and its trade-off.",
        },
    ]
    for review in reviews or []:
        questions.append(
            {
                "format": "explain_back",
                "topic_position": review,
                "is_review": True,
                "prompt": f"Review: what do you remember about topic {review}?",
                "options": [],
                "answer_key": "A model recollection.",
                "rubric": ["recalls the idea", "recalls the reason"],
                "reference": "The idea and the reason.",
            }
        )
    return {"questions": questions}


def script_questions(model_client, topic: int, *, reviews: list[int] | None = None) -> None:
    model_client.script(str(TaskSlot.QUIZ_QUESTIONS), question_set(topic, reviews=reviews))


def script_grade(
    model_client, band: str = "correct", *, misconception: str = "", worked: str = ""
) -> None:
    model_client.script(
        str(TaskSlot.QUIZ_GRADING),
        {
            "band": band,
            "feedback": f"Graded {band}: here is why.",
            "misconception": misconception,
            "worked_explanation": worked,
        },
    )


async def correct_letter(db) -> str:
    """The shuffled position of the right option in the open question."""
    row = await db.fetchrow(
        """
        select q.answer_key from quiz_questions q
        join learning_sessions s on s.id = q.session_id
        where s.status = 'open' and q.format = 'multiple_choice' and not q.is_review
        order by q.id desc limit 1
        """
    )
    return row["answer_key"]


async def run_session(
    worker,
    db,
    clock,
    settings,
    model_client,
    *,
    topic: int,
    reviews: list[int] | None = None,
    bands: tuple[str, ...] = ("correct", "correct"),
    review_bands: tuple[str, ...] = (),
) -> None:
    """Ready, lesson, three questions and any reviews, all answered."""
    script_lesson(model_client)
    script_questions(model_client, topic, reviews=reviews)
    await inject(db, clock, "ready")
    await drive(worker, db, clock, settings=settings)
    await inject(db, clock, await correct_letter(db))
    await drive(worker, db, clock, settings=settings)
    for band in (*bands, *review_bands):
        script_grade(model_client, band)
        await inject(db, clock, f"My answer, which is {band}.")
        await drive(worker, db, clock, settings=settings)
