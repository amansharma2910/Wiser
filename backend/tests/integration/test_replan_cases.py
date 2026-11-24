"""Weekly re-plan integration cases.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_weekly-replan_2.md.
A two-week course is approved through the real planner, then seeded with
past sessions by the dev seed aid so a weekly message falls due at once,
which is how manual test 31 reaches it too.
"""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

import pytest

from wiser.dev_seed import SeedRefusedError, seed_progress
from wiser.models import TaskSlot
from wiser.telemetry.base import Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import drive, inject, last_outbox_id, outbox_bodies
from support.sessions import approve_course, fire_timers, pending_timers

pytestmark = pytest.mark.integration


def read_file(path) -> str:
    """A blocking read in an async test, kept behind a helper as the planner
    and session suites do: the course file is kilobytes, read once."""
    return Path(path).read_text()


@pytest.fixture
def worker(db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner, verifier):
    return Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=Handler(
            planner, sessions, nudges=nudger, replans=replanner, verifier=verifier
        ).handle,
    )


async def two_weeks_seeded(worker, db, clock, settings, model_client, search_adapter, band="wrong"):
    await approve_course(
        worker, db, clock, settings, model_client, search_adapter, days=14, topics=4
    )
    assert await db.fetchval("select next_weekly_at from courses") is not None
    await seed_progress(db, settings, now=clock.now(), sessions=5, band=band)


async def spans(db) -> dict[int, int]:
    rows = await db.fetch("select position, scheduled_day from topics order by position")
    return {row["position"]: row["scheduled_day"] for row in rows}


def valid_draft(current: dict[int, int], *, taught_through=5, days=15, reinforce=(1, 2)) -> dict:
    remaining = {p: d for p, d in current.items() if d > taught_through}
    return {
        "topics": [{"position": p, "scheduled_day": d + 1} for p, d in sorted(remaining.items())],
        "reinforce": list(reinforce),
        "estimated_days": days,
        "explanation": "A slower pace for the second half, with the first topics revisited.",
    }


async def weekly(worker, db, clock, settings) -> None:
    await fire_timers(db, clock)
    await drive(worker, db, clock, settings=settings)


# --------------------------------------------- case 4, WR-AC-1, 3, 7, 8, 11


class TestCase4WeeklyMessageAndApproval:
    async def test_summary_and_proposal_arrive_together_then_apply_on_approve(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter, course_dir
    ):
        await two_weeks_seeded(worker, db, clock, settings, model_client, search_adapter)
        before = await spans(db)
        course = await db.fetchrow("select * from courses")
        model_client.script(str(TaskSlot.REPLAN), valid_draft(before))
        mark = await last_outbox_id(db)
        await weekly(worker, db, clock, settings)

        bodies = await outbox_bodies(db, after=mark)
        weekly_msgs = [b for b in bodies if "Your week in review" in b]
        assert len(weekly_msgs) == 1
        assert "Suggested plan change" in weekly_msgs[0] and "/approve" in weekly_msgs[0]
        assert "Sessions completed this week: 5" in weekly_msgs[0]
        proposal = await db.fetchrow("select * from replan_proposals")
        assert (proposal["status"], proposal["trigger"]) == ("pending", "weekly")
        reminder = await pending_timers(db, kind="replan", purpose="reminder")
        assert len(reminder) == 1
        # The next weekly message is armed a week on.
        assert len(await pending_timers(db, kind="replan", purpose="weekly")) == 1

        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)
        after = await db.fetchrow("select * from courses")
        assert after["estimated_days"] == 15
        assert after["estimated_end_date"] == course["estimated_end_date"] + timedelta(days=1)
        assert after["first_estimated_days"] == 14
        assert after["first_end_date"] == course["first_end_date"]
        assert after["syllabus_version"] > course["syllabus_version"]
        assert after["review_cap"] == 3
        moved = await spans(db)
        assert all(moved[p] == d + 1 for p, d in before.items() if d > 5)
        assert all(moved[p] == d for p, d in before.items() if d <= 5)
        boxes = await db.fetch("select topic_position, box from review_state order by 1")
        assert {(r["topic_position"], r["box"]) for r in boxes} >= {(1, 1), (2, 1)}
        statuses = await db.fetch(
            "select status from syllabus_versions where session_id = $1 order by version",
            course["session_id"],
        )
        assert [r["status"] for r in statuses].count("approved") == 1
        assert await db.fetchval("select status from replan_proposals") == "approved"
        assert "Done. Your plan is updated." in (await outbox_bodies(db))[-1]
        content = read_file(after["markdown_path"])
        assert content.count("Re-plan applied") == 1
        approved = [p for n, p in telemetry.events if n == str(Event.REPLAN_APPROVED)]
        assert approved[0]["via"] == "command"
        assert telemetry.count(Event.TOPIC_REINFORCED) == 2

        # WR-AC-16: a second approval applies nothing more.
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)
        assert (await db.fetchrow("select * from courses"))["estimated_days"] == 15
        assert "no proposed plan change" in (await outbox_bodies(db))[-1]

    async def test_exactly_one_reminder(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await two_weeks_seeded(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.REPLAN), valid_draft(await spans(db)))
        await weekly(worker, db, clock, settings)
        clock.advance(seconds=25 * 3600)
        await weekly(worker, db, clock, settings)
        clock.advance(seconds=25 * 3600)
        await weekly(worker, db, clock, settings)
        bodies = await outbox_bodies(db)
        assert sum("still waiting. Reply /approve" in b for b in bodies) == 1
        assert telemetry.count(Event.REPLAN_REMINDED) == 1


# ------------------------------------------------- case 4, WR-AC-4, WR-AC-5


class TestCase2NothingUnvalidatedIsShown:
    @pytest.mark.parametrize(
        "mutate",
        [
            lambda d: d["topics"].pop(),  # a topic dropped
            lambda d: d.update(estimated_days=40),  # past the 3-day cap
            lambda d: d.update(reinforce=[4]),  # a topic not weak
        ],
    )
    async def test_an_out_of_bounds_proposal_is_discarded(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter, mutate
    ):
        await two_weeks_seeded(worker, db, clock, settings, model_client, search_adapter)
        draft = valid_draft(await spans(db))
        mutate(draft)
        model_client.script(str(TaskSlot.REPLAN), draft)
        await weekly(worker, db, clock, settings)
        message = next(b for b in await outbox_bodies(db) if "Your week in review" in b)
        assert "No plan change this week: no safe change could be found" in message
        assert await db.fetchval("select count(*) from replan_proposals") == 0
        assert telemetry.count(Event.REPLAN_DISCARDED) == 1


# ------------------------------------------------------- case 7, WR-AC-9, 10


class TestCase7TheApprovalGate:
    async def proposal_pending(self, worker, db, clock, settings, model_client, search_adapter):
        await two_weeks_seeded(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.REPLAN), valid_draft(await spans(db)))
        await weekly(worker, db, clock, settings)
        assert await db.fetchval("select status from replan_proposals") == "pending"

    async def test_a_plain_approval_is_classified_and_applied(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await self.proposal_pending(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.APPROVAL_INTENT), {"intent": "approve"})
        await inject(db, clock, "sounds good, go for it")
        await drive(worker, db, clock, settings=settings)
        assert await db.fetchval("select status from replan_proposals") == "approved"
        approved = [p for n, p in telemetry.events if n == str(Event.REPLAN_APPROVED)]
        assert approved[0]["via"] == "classifier"

    async def test_a_plain_decline_lapses_the_proposal(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await self.proposal_pending(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.APPROVAL_INTENT), {"intent": "decline"})
        await inject(db, clock, "no thanks, keep it")
        await drive(worker, db, clock, settings=settings)
        row = await db.fetchrow("select status, status_reason from replan_proposals")
        assert (row["status"], row["status_reason"]) == ("lapsed", "declined")
        assert (await db.fetchrow("select estimated_days from courses"))["estimated_days"] == 14

    async def test_an_unrelated_reply_goes_back_to_the_session_engine(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await self.proposal_pending(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.APPROVAL_INTENT), {"intent": "none"})
        mark = await last_outbox_id(db)
        await inject(db, clock, "nice weather today")
        await drive(worker, db, clock, settings=settings)
        assert await db.fetchval("select status from replan_proposals") == "pending"
        # The session engine answered it as chatter, once.
        assert len(await outbox_bodies(db, after=mark)) == 1

    async def test_yes_at_a_waiting_checkin_starts_the_session_not_the_replan(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await self.proposal_pending(worker, db, clock, settings, model_client, search_adapter)
        checkin = (await pending_timers(db, purpose="checkin"))[0]["due_at"]
        clock.set(checkin + timedelta(seconds=1))
        await weekly(worker, db, clock, settings)
        await inject(db, clock, "yes")
        await drive(worker, db, clock, settings=settings)
        assert model_client.calls_for(str(TaskSlot.APPROVAL_INTENT)) == []
        assert await db.fetchval("select status from replan_proposals") == "pending"
        started = await db.fetchval(
            "select started_at from learning_sessions where status = 'open'"
        )
        assert started is not None


# ------------------------------------------------- case 13, WR-AC-17, case 10


class TestCase13SpendAndRunway:
    async def test_at_the_ceiling_the_summary_goes_alone_and_nothing_pauses(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await two_weeks_seeded(worker, db, clock, settings, model_client, search_adapter)
        await db.execute("update courses set run_ceiling_usd = 0")
        await weekly(worker, db, clock, settings)
        message = next(b for b in await outbox_bodies(db) if "Your week in review" in b)
        assert "running budget is used up" in message
        assert model_client.calls_for(str(TaskSlot.REPLAN)) == []
        assert await db.fetchval("select status from courses") == "active"

    async def test_no_replan_with_fewer_than_three_study_days_left(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await approve_course(
            worker, db, clock, settings, model_client, search_adapter, days=7, topics=3
        )
        await seed_progress(db, settings, now=clock.now(), sessions=5, band="correct")
        await weekly(worker, db, clock, settings)
        message = next(b for b in await outbox_bodies(db) if "Your week in review" in b)
        assert "too few study days left" in message
        assert model_client.calls_for(str(TaskSlot.REPLAN)) == []


# ---------------------------------------------------------- case 14, WR-AC-19


class TestCase14TheSeedAid:
    async def test_the_seed_aid_refuses_production(self, db, settings, clock):
        with pytest.raises(SeedRefusedError):
            await seed_progress(
                db,
                settings.model_copy(update={"environment": "production"}),
                now=clock.now(),
                sessions=3,
                band="wrong",
            )
