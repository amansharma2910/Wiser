"""Course-planner v2, integration test cases 6 to 13: active days per week.

Numbering follows QA section 12.3 of
docs/plans/implementation_plan_course-planner_2.md. The real worker, fakes
for the channel, gateway and search, real Postgres and a temporary course
directory, as in tests/integration/test_planner_cases.py.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import asyncpg
import pytest

from wiser.gateway.base import ModelAuthError
from wiser.models import SessionStatus, TaskSlot
from wiser.telemetry.base import Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import (
    draft_payload,
    drive,
    estimate_payload,
    inject,
    outbox_bodies,
    script_extraction,
    script_minutes,
    session_of,
)

pytestmark = pytest.mark.integration

CONCEPT = "Postgres advisory locks"


@pytest.fixture
def worker(db, settings, clock, telemetry, alerter, planner) -> Worker:
    return Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=Handler(planner).handle,
    )


async def walk(worker, db, clock, settings, replies, *, setup=f"/setup {CONCEPT}"):
    """Send /setup and each reply in turn, driving the worker between them."""
    await inject(db, clock, setup)
    for reply in replies:
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, reply)
    clock.advance(seconds=settings.debounce_seconds + 1)
    await worker.run_once()
    await drive(worker, db, clock, settings=settings, limit=3)


def read_file(path) -> str:
    """Blocking, but kilobytes read once in a test; kept out of the async body."""
    return Path(path).read_text()


def hit(url: str, score: float):
    from wiser.models import SearchHit

    return SearchHit(url=url, title=f"Page at {url}", score=score, text="useful page text " * 30)


async def plan_and_approve(worker, db, clock, settings, model_client, search_adapter, replies):
    model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=14))
    model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload())
    search_adapter.set_default_results([hit("https://a.example.com/one", 0.95)])
    await walk(worker, db, clock, settings, replies)
    await drive(worker, db, clock, settings=settings)
    await inject(db, clock, "/approve")
    await drive(worker, db, clock, settings=settings)
    course = await db.fetchrow("select * from courses")
    assert course is not None
    return course


# --------------------------------------------------------------- case 6


class TestCase6DaysFromAnyReply:
    async def test_a_short_goal_reply_mentioning_days(
        self, db, settings, clock, worker, model_client
    ):
        """CP-AC-18. Short, so it skipped the model in v1; the prefilter sends it."""
        script_extraction(model_client, "ship a feature at work", active_days=5)
        script_minutes(model_client, 60)
        await walk(worker, db, clock, settings, ["beginner", "ship a feature, weekdays only", "1h"])

        session = await session_of(db)
        assert session is not None
        assert session.intake["goal"] == "ship a feature at work"
        assert session.intake["active_days"] == 5
        assert session.status is SessionStatus.PLANNING

    async def test_the_minutes_reply(self, db, settings, clock, worker, model_client):
        """v2 success criterion 2: "1 hour a day, weekdays only"."""
        script_minutes(model_client, 60, active_days=5)
        await walk(
            worker, db, clock, settings, ["beginner", "ship it", "1 hour a day, weekdays only"]
        )

        session = await session_of(db)
        assert session is not None
        assert session.intake["minutes_per_day"] == 60
        assert session.intake["active_days"] == 5

    async def test_a_setup_line(self, db, settings, clock, worker, model_client):
        """ADR 0016 decision 3. The concept is stored without the day phrase."""
        script_extraction(model_client, "Rust", active_days=5)
        script_minutes(model_client, 30)
        await walk(
            worker,
            db,
            clock,
            settings,
            ["beginner", "ship it", "30"],
            setup="/setup Rust, weekdays",
        )

        session = await session_of(db)
        assert session is not None
        assert session.intake["concept"] == "Rust"
        assert session.intake["active_days"] == 5

    async def test_no_days_off_is_seven(self, db, settings, clock, worker, model_client):
        """v2 success criterion 1, the reported reply."""
        script_minutes(model_client, 60, active_days=7)
        await walk(
            worker, db, clock, settings, ["beginner", "ship it", "1 hour a day. No days off"]
        )

        session = await session_of(db)
        assert session is not None
        assert session.intake["minutes_per_day"] == 60
        assert session.intake["active_days"] == 7


class TestCase6LatestStatementWins:
    async def test_days_from_the_goal_survive_a_minutes_reply_without_them(
        self, db, settings, clock, worker, model_client
    ):
        """CP-AC-20."""
        script_extraction(model_client, "ship it", active_days=5)
        script_minutes(model_client, 60)
        await walk(worker, db, clock, settings, ["beginner", "ship it, weekdays", "1 hour"])

        session = await session_of(db)
        assert session is not None
        assert session.intake["active_days"] == 5

    async def test_a_later_statement_replaces_an_earlier_one(
        self, db, settings, clock, worker, model_client
    ):
        script_extraction(model_client, "ship it", active_days=5)
        script_minutes(model_client, 60, active_days=3)
        await walk(
            worker, db, clock, settings, ["beginner", "ship it, weekdays", "1h, 3 days a week"]
        )

        session = await session_of(db)
        assert session is not None
        assert session.intake["active_days"] == 3

    async def test_an_out_of_range_count_is_ignored(
        self, db, settings, clock, worker, model_client
    ):
        """CP-AC-19. "8 days a week" keeps the current value."""
        script_extraction(model_client, "ship it", active_days=8)
        script_minutes(model_client, 60)
        await walk(worker, db, clock, settings, ["beginner", "ship it, 8 days a week", "1 hour"])

        session = await session_of(db)
        assert session is not None
        assert "active_days" not in session.intake


# --------------------------------------------------------------- case 7


class TestCase7CallCounts:
    async def test_an_intake_with_no_days_makes_no_extraction_call(
        self, db, settings, clock, worker, model_client
    ):
        """CP-AC-21. v1's calls exactly: the minutes reading and nothing else."""
        script_minutes(model_client, 20)
        await walk(worker, db, clock, settings, ["beginner", "ship a feature at work", "20"])

        assert model_client.calls_for(str(TaskSlot.INTAKE_EXTRACTION)) == []
        assert len(model_client.calls_for(str(TaskSlot.INTAKE_MINUTES))) == 1

    async def test_one_short_reply_with_days_makes_one_call(
        self, db, settings, clock, worker, model_client
    ):
        script_extraction(model_client, "ship it", active_days=5)
        script_minutes(model_client, 20)
        await walk(worker, db, clock, settings, ["beginner", "ship it, weekdays", "20"])

        assert len(model_client.calls_for(str(TaskSlot.INTAKE_EXTRACTION))) == 1


# --------------------------------------------------------------- case 8


class TestCase8WeeklyTotals:
    @pytest.mark.parametrize(
        ("minutes", "days", "expected_minutes", "expected_days"),
        [(300, 5, 60, 5), (300, 0, 43, None), (150, 4, 38, 4)],
    )
    async def test_a_weekly_total_becomes_daily_minutes(
        self,
        db,
        settings,
        clock,
        worker,
        model_client,
        minutes,
        days,
        expected_minutes,
        expected_days,
    ):
        """CP-AC-22 and v2 success criterion 4."""
        script_minutes(model_client, minutes, per_week=True, active_days=days)
        await walk(worker, db, clock, settings, ["beginner", "ship it", "5 hours a week"])

        session = await session_of(db)
        assert session is not None
        assert session.intake["minutes_per_day"] == expected_minutes
        assert session.intake.get("active_days") == expected_days

    async def test_a_weekly_total_over_the_bound_asks_again(
        self, db, settings, clock, worker, model_client
    ):
        """20 hours over 1 day is 1200 minutes a day, outside 5 to 240."""
        script_minutes(model_client, 1200, per_week=True, active_days=1)
        await walk(worker, db, clock, settings, ["beginner", "ship it", "20 hours a week, 1 day"])

        session = await session_of(db)
        assert session is not None
        assert "minutes_per_day" not in session.intake
        assert session.status is SessionStatus.INTAKE


# --------------------------------------------------------------- case 9


class TestCase9CalendarTime:
    async def test_five_days_a_week_stretches_the_end_date(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """CP-AC-23 and v2 success criterion 2."""
        script_minutes(model_client, 60, active_days=5)
        course = await plan_and_approve(
            worker, db, clock, settings, model_client, search_adapter,
            ["beginner", "ship it", "1 hour a day, weekdays"],
        )  # fmt: skip

        assert course["estimated_days"] == 14
        assert course["active_days"] == 5
        assert course["estimated_end_date"] - course["start_date"] == timedelta(days=19)
        topics = await db.fetch("select scheduled_day from topics order by position")
        assert all(1 <= row["scheduled_day"] <= 14 for row in topics)
        assert telemetry.properties_for(Event.COURSE_CREATED)[0]["planned_weeks"] == 3

    async def test_sixteen_study_days_at_five_a_week_warn(
        self, db, settings, clock, telemetry, worker, model_client
    ):
        """CP-AC-24 and v2 success criterion 5: 23 calendar days."""
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=16))
        script_minutes(model_client, 60, active_days=5)
        await walk(worker, db, clock, settings, ["beginner", "ship it", "1h weekdays"])
        await drive(worker, db, clock, settings=settings, limit=4)

        estimate = telemetry.properties_for(Event.LENGTH_ESTIMATE_PRODUCED)[0]
        assert estimate["over_threshold"] is True
        assert estimate["estimated_weeks"] == 4
        assert "about 4 weeks" in " ".join(await outbox_bodies(db))

    async def test_sixteen_study_days_every_day_do_not(
        self, db, settings, clock, telemetry, worker, model_client
    ):
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=16))
        script_minutes(model_client, 60)
        await walk(worker, db, clock, settings, ["beginner", "ship it", "1h"])
        await drive(worker, db, clock, settings=settings, limit=4)

        estimate = telemetry.properties_for(Event.LENGTH_ESTIMATE_PRODUCED)[0]
        assert estimate["over_threshold"] is False


# --------------------------------------------------------------- case 10


class TestCase10BothStoresAgree:
    async def test_the_row_and_the_file_state_the_same_active_days(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """CP-AC-26 and CP-AC-25."""
        script_minutes(model_client, 60, active_days=5)
        course = await plan_and_approve(
            worker, db, clock, settings, model_client, search_adapter,
            ["beginner", "ship it", "1 hour a day, weekdays"],
        )  # fmt: skip

        content = read_file(course["markdown_path"])
        assert course["active_days"] == 5
        assert "5 days a week" in content
        assert "(14 study days over 20 days)" in content
        assert "5 days a week, about 60 minutes a day" in " ".join(await outbox_bodies(db))

    async def test_nothing_stated_is_seven_on_the_course(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """CP-AC-19 and CP-AC-23 characterisation: v1's dates exactly."""
        script_minutes(model_client, 20)
        course = await plan_and_approve(
            worker, db, clock, settings, model_client, search_adapter,
            ["beginner", "ship it", "20"],
        )  # fmt: skip

        assert course["active_days"] == 7
        assert course["estimated_end_date"] - course["start_date"] == timedelta(days=13)


# --------------------------------------------------------------- case 11


async def a_planner_session(db, scope: str) -> int:
    """The course row's foreign key needs a closed planner session behind it."""
    return await db.fetchval(
        "insert into planner_sessions (budget_scope, chat_id, status) "
        "values ($1, 1, 'approved') returning id",
        scope,
    )


class TestCase11TheColumn:
    async def test_a_row_written_without_the_column_reads_seven(self, db):
        """CP-AC-27. The default is the backfill for every pre-v2 course."""
        session_id = await a_planner_session(db, "scope-1")
        await db.execute(
            """
            insert into courses (
                budget_scope, session_id, concept, level, goal, minutes_per_day, start_date,
                estimated_end_date, estimated_days, status, syllabus_version,
                created_at, updated_at
            )
            values ('scope-1', $1, 'c', 'l', 'g', 20, current_date, current_date + 13, 14,
                    'active', 1, now(), now())
            """,
            session_id,
        )
        assert await db.fetchval("select active_days from courses") == 7

    @pytest.mark.parametrize("days", [0, 8])
    async def test_the_column_rejects_out_of_range(self, db, days):
        session_id = await a_planner_session(db, "scope-2")
        with pytest.raises(asyncpg.CheckViolationError):
            await db.execute(
                """
                insert into courses (
                    budget_scope, session_id, concept, level, goal, minutes_per_day,
                    start_date, estimated_end_date, estimated_days, status, syllabus_version,
                    created_at, updated_at, active_days
                )
                values ('scope-2', $2, 'c', 'l', 'g', 20, current_date, current_date + 13, 14,
                        'active', 1, now(), now(), $1)
                """,
                days,
                session_id,
            )

    async def test_the_migration_round_trips_without_moving_dates(self, db, migrated_database):
        """CP-AC-27. Downgrade drops only the column; upgrade restores 7, and a
        course's stored dates are untouched either way."""
        session_id = await a_planner_session(db, "scope-3")
        await db.execute(
            """
            insert into courses (
                budget_scope, session_id, concept, level, goal, minutes_per_day, start_date,
                estimated_end_date, estimated_days, status, syllabus_version, active_days
            )
            values ('scope-3', $1, 'c', 'l', 'g', 20, '2026-12-01', '2026-12-14', 14,
                    'active', 1, 5)
            """,
            session_id,
        )
        before = await db.fetchrow("select start_date, estimated_end_date from courses")

        assert alembic("downgrade", "0002", dsn=migrated_database) == 0
        columns = await db.fetch(
            "select column_name from information_schema.columns where table_name = 'courses'"
        )
        assert "active_days" not in {row["column_name"] for row in columns}
        assert alembic("upgrade", "head", dsn=migrated_database) == 0

        after = await db.fetchrow("select start_date, estimated_end_date, active_days from courses")
        assert (after["start_date"], after["estimated_end_date"]) == tuple(before)
        assert after["active_days"] == 7


def alembic(*args: str, dsn: str) -> int:
    return subprocess.run(
        ["alembic", *args],
        env=dict(os.environ, WISER_DATABASE_URL=dsn),
        capture_output=True,
        cwd=Path(__file__).resolve().parents[2],
        check=False,
    ).returncode


# --------------------------------------------------------------- case 12


class TestCase12Telemetry:
    async def test_a_stated_count_is_recorded_by_field_never_by_words(
        self, db, settings, clock, telemetry, worker, model_client
    ):
        """CP-AC-28."""
        script_minutes(model_client, 60, active_days=5)
        await walk(worker, db, clock, settings, ["beginner", "ship it", "1 hour, weekdays only"])

        days = [
            p
            for p in telemetry.properties_for(Event.INTAKE_FIELD_CAPTURED)
            if p["field"] == "active_days"
        ]
        assert [p["stated"] for p in days] == [True]
        assert "weekdays" not in str(days)


# --------------------------------------------------------------- case 13


class TestCase13AFailedExtraction:
    async def test_the_field_keeps_the_raw_text_and_days_are_unchanged(
        self, db, settings, clock, worker, model_client
    ):
        """CP-AC-29."""
        await inject(db, clock, f"/setup {CONCEPT}")
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, "beginner")
        await drive(worker, db, clock, settings=settings, limit=4)
        model_client.fail_next = 1
        model_client.fail_with = ModelAuthError
        await inject(db, clock, "ship it, weekdays only")
        await drive(worker, db, clock, settings=settings, limit=4)

        session = await session_of(db)
        assert session is not None
        assert session.intake["goal"] == "ship it, weekdays only"
        assert "active_days" not in session.intake
        assert session.status is SessionStatus.INTAKE
