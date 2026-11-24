"""Phase 4 cases added on 2026-11-24 for the criteria the first build left
without an automated test, the two known limits it closed, the Should
commands and the eval gates.

The real worker and router with all three owners, fakes for every vendor,
real Postgres.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from wiser.channels.fake import SimulatedProcessDeath
from wiser.dev_seed import seed_progress
from wiser.models import TaskSlot
from wiser.repository import insert_timer
from wiser.telemetry.base import FORBIDDEN_PROPERTIES, Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import drive, inject, last_outbox_id, outbox_bodies
from support.sessions import (
    approve_course,
    fire_timers,
    pending_timers,
    reach_checkin,
    run_session,
    script_lesson,
)

pytestmark = pytest.mark.integration
BACKEND = Path(__file__).resolve().parents[2]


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


def crashing_worker(db, settings, clock, telemetry, alerter, planner, sessions, owners):
    armed = settings.model_copy(update={"fault_injection": "crash_mid_step"})
    return armed, Worker(
        db,
        settings=armed,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=Handler(planner, sessions, **owners).handle,
    )


async def say(worker, db, clock, settings, text: str) -> None:
    await inject(db, clock, text)
    await drive(worker, db, clock, settings=settings)


async def spans(db) -> dict[int, int]:
    rows = await db.fetch("select position, scheduled_day from topics order by position")
    return {row["position"]: row["scheduled_day"] for row in rows}


def draft(current, *, taught_through=5, days=15, reinforce=(1,)) -> dict:
    remaining = {p: d for p, d in current.items() if d > taught_through}
    return {
        "topics": [{"position": p, "scheduled_day": d + 1} for p, d in sorted(remaining.items())],
        "reinforce": list(reinforce),
        "estimated_days": days,
        "explanation": "A steadier pace for what is left.",
    }


async def seeded(worker, db, clock, settings, model_client, search_adapter, *, days=14, topics=4):
    await approve_course(
        worker, db, clock, settings, model_client, search_adapter, days=days, topics=topics
    )
    await seed_progress(db, settings, now=clock.now(), sessions=5, band="wrong")


async def weekly(worker, db, clock, settings) -> None:
    await fire_timers(db, clock)
    await drive(worker, db, clock, settings=settings)


async def stall_to_pause(worker, db, clock, settings) -> None:
    for _ in range(4):
        nxt = sorted(t["due_at"] for t in await pending_timers(db, kind="nudge"))[0]
        clock.set(nxt + timedelta(seconds=1))
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)


# ------------------------------------------------------------ known limits


class TestKnownLimitsClosed:
    async def test_plain_verify_works_while_a_proposal_is_pending(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await seeded(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.REPLAN), draft(await spans(db)))
        await weekly(worker, db, clock, settings)
        assert await db.fetchval("select status from replan_proposals") == "pending"
        model_client.script(str(TaskSlot.APPROVAL_INTENT), {"intent": "none"})
        model_client.script(str(TaskSlot.VERIFY_INTENT), {"is_request": True, "item": 2})
        await say(worker, db, clock, settings, "is the second link any good?")
        assert "Verify reading 2" in (await outbox_bodies(db))[-1]
        assert await db.fetchval("select status from replan_proposals") == "pending"

    async def test_a_missed_pause_holds_for_a_message_later_in_the_same_batch(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, settings)
        for _ in range(3):
            nxt = sorted(t["due_at"] for t in await pending_timers(db, kind="nudge"))[0]
            clock.set(nxt + timedelta(seconds=1))
            await weekly(worker, db, clock, settings)
        pause = (await pending_timers(db, kind="nudge"))[0]
        assert pause["payload"]["purpose"] == "pause"
        clock.set(pause["due_at"] + timedelta(seconds=1))
        await fire_timers(db, clock)  # the pause timer's event first
        await inject(db, clock, "ready")  # then the learner, in the same batch
        script_lesson(model_client)
        await drive(worker, db, clock, settings=settings)
        assert await db.fetchval("select status from courses") == "paused"
        session = await db.fetchrow("select * from learning_sessions")
        assert session["started_at"] is None
        assert model_client.calls_for(str(TaskSlot.SESSION_LESSON)) == []


# ----------------------------------------------------- the Should commands


class TestStatusShowsAccountability:
    async def test_status_names_the_next_reminder_and_the_pause(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """Nudge-policy S1."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, settings)
        await say(worker, db, clock, settings, "/status")
        status = (await outbox_bodies(db))[-1]
        assert "Next reminder:" in status
        assert "the course pauses on" in status
        assert "can still move the end date by up to 3 days" in status

    async def test_status_names_a_pending_plan_change(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """Weekly-replan S1."""
        await seeded(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.REPLAN), draft(await spans(db)))
        await weekly(worker, db, clock, settings)
        await say(worker, db, clock, settings, "/status")
        status = (await outbox_bodies(db))[-1]
        assert "Reply /approve to apply it" in status
        assert "Next weekly summary:" in status


class TestPreviewsSendNothing:
    async def test_replan_preview_generates_and_validates_without_storing(
        self, db, settings, clock, worker, model_client, search_adapter, replanner
    ):
        """Weekly-replan S2."""
        await seeded(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.REPLAN), draft(await spans(db)))
        mark = await last_outbox_id(db)
        report = await replanner.preview(now=clock.now())
        assert report["errors"] == []
        assert report["proposal"]["estimated_days"] == 15
        assert await db.fetchval("select count(*) from replan_proposals") == 0
        assert await last_outbox_id(db) == mark

    async def test_verify_source_grades_without_storing(
        self, db, settings, clock, worker, model_client, search_adapter, verifier
    ):
        """Material-verifier S2."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(
            str(TaskSlot.VERIFY_GRADE),
            {
                "verdict": "mixed",
                "justification": "Partly on topic.",
                "core_ideas": ["a", "b", "c"],
            },
        )
        mark = await last_outbox_id(db)
        report = await verifier.preview(1, now=clock.now())
        assert report["verdict"] == "mixed"
        assert (
            await db.fetchval("select count(*) from read_list_items where verdict is not null") == 0
        )
        assert await last_outbox_id(db) == mark

    async def test_nudge_log_prints_every_nudge(
        self, db, settings, clock, worker, model_client, search_adapter, capsys
    ):
        """Nudge-policy S2."""
        from wiser.cli_accountability import cmd_nudge_log

        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, settings)
        nxt = (await pending_timers(db, kind="nudge"))[0]["due_at"]
        clock.set(nxt + timedelta(seconds=1))
        await weekly(worker, db, clock, settings)
        code = await cmd_nudge_log(argparse.Namespace(course=None), SimpleNamespace(db=db))
        out = capsys.readouterr().out
        assert code == 0
        assert "level 1 [escalating-daily-v1, unstarted" in out and "sent" in out


# --------------------------------------------------------------- the gates


class TestEvalGates:
    def runtime(self, db, gateway):
        return SimpleNamespace(db=db, gateway=gateway)

    async def test_an_unconfirmed_set_is_refused_without_draft(self, db, gateway):
        from wiser.cli_accountability import cmd_verify_eval

        args = argparse.Namespace(set=None, ceiling=1.0, draft=False)
        assert await cmd_verify_eval(args, self.runtime(db, gateway)) == 3

    async def test_verify_eval_passes_at_eight_of_ten(self, db, gateway, model_client, tmp_path):
        from wiser.cli_accountability import cmd_verify_eval

        data = json.loads((BACKEND / "evals" / "source_set.json").read_text())
        labels = [s["label"] for s in data["sources"]]
        wrong = {"worth_reading": "skip", "mixed": "skip", "skip": "worth_reading"}
        for index, label in enumerate(labels):
            verdict = label if index >= 2 else wrong[label]
            model_client.script(
                str(TaskSlot.VERIFY_GRADE),
                {"verdict": verdict, "justification": "j", "core_ideas": ["a", "b", "c"]},
            )
        args = argparse.Namespace(set=None, ceiling=1.0, draft=True)
        assert await cmd_verify_eval(args, self.runtime(db, gateway)) == 0
        model_client.reset()
        for index, label in enumerate(labels):
            verdict = label if index >= 3 else wrong[label]
            model_client.script(
                str(TaskSlot.VERIFY_GRADE),
                {"verdict": verdict, "justification": "j", "core_ideas": ["a", "b", "c"]},
            )
        assert await cmd_verify_eval(args, self.runtime(db, gateway)) == 1

    async def test_approval_eval_fails_on_one_false_approval(self, db, gateway, model_client):
        from wiser.cli_accountability import cmd_approval_eval

        data = json.loads((BACKEND / "evals" / "approval_set.json").read_text())
        for reply in data["replies"]:
            intent = "approve" if reply["label"] == "approve" else "none"
            model_client.script(str(TaskSlot.APPROVAL_INTENT), {"intent": intent})
        args = argparse.Namespace(set=None, ceiling=1.0, draft=True)
        assert await cmd_approval_eval(args, self.runtime(db, gateway)) == 0
        model_client.reset()
        first_other = next(i for i, r in enumerate(data["replies"]) if r["label"] != "approve")
        for index, reply in enumerate(data["replies"]):
            intent = "approve" if reply["label"] == "approve" or index == first_other else "none"
            model_client.script(str(TaskSlot.APPROVAL_INTENT), {"intent": intent})
        assert await cmd_approval_eval(args, self.runtime(db, gateway)) == 1


# ------------------------------------------- crash exactly-once, three owners


class TestCrashExactlyOnce:
    async def test_a_nudge_is_sent_once_after_a_crash(
        self,
        db,
        settings,
        clock,
        telemetry,
        alerter,
        planner,
        sessions,
        nudger,
        replanner,
        verifier,
        worker,
        model_client,
        search_adapter,
        monkeypatch,
    ):
        """NP-AC-11."""
        import wiser.faults

        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, settings)
        owners = {"nudges": nudger, "replans": replanner, "verifier": verifier}
        armed, crashing = crashing_worker(
            db, settings, clock, telemetry, alerter, planner, sessions, owners
        )
        monkeypatch.setattr(
            wiser.faults.os, "_exit", lambda code: (_ for _ in ()).throw(SimulatedProcessDeath())
        )
        nudger._gateway._settings = armed
        nxt = (await pending_timers(db, kind="nudge"))[0]["due_at"]
        clock.set(nxt + timedelta(seconds=1))
        await fire_timers(db, clock)
        clock.advance(seconds=settings.debounce_seconds + 1)
        with pytest.raises(SimulatedProcessDeath):
            await crashing.run_once()
        monkeypatch.undo()
        nudger._gateway._settings = settings
        clock.advance(seconds=settings.claim_lease_seconds + 1)
        await drive(worker, db, clock, settings=settings)
        assert await db.fetchval("select count(*) from nudges where level = 1") == 1
        assert await db.fetchval("select count(*) from outbox where reason = 'nudge'") == 1

    async def test_a_weekly_message_and_an_apply_happen_once_after_a_crash(
        self,
        db,
        settings,
        clock,
        telemetry,
        alerter,
        planner,
        sessions,
        nudger,
        replanner,
        verifier,
        worker,
        model_client,
        search_adapter,
        monkeypatch,
    ):
        """WR-AC-15."""
        import wiser.faults

        await seeded(worker, db, clock, settings, model_client, search_adapter)
        owners = {"nudges": nudger, "replans": replanner, "verifier": verifier}
        armed, crashing = crashing_worker(
            db, settings, clock, telemetry, alerter, planner, sessions, owners
        )
        monkeypatch.setattr(
            wiser.faults.os, "_exit", lambda code: (_ for _ in ()).throw(SimulatedProcessDeath())
        )
        replanner._gateway._settings = armed
        model_client.script(str(TaskSlot.REPLAN), draft(await spans(db)))
        await fire_timers(db, clock)
        clock.advance(seconds=settings.debounce_seconds + 1)
        with pytest.raises(SimulatedProcessDeath):
            await crashing.run_once()
        monkeypatch.undo()
        replanner._gateway._settings = settings
        model_client.script(str(TaskSlot.REPLAN), draft(await spans(db)))
        clock.advance(seconds=settings.claim_lease_seconds + 1)
        await drive(worker, db, clock, settings=settings)
        bodies = await outbox_bodies(db)
        assert sum("Your week in review" in b for b in bodies) == 1
        assert await db.fetchval("select count(*) from replan_proposals") == 1
        await say(worker, db, clock, settings, "/approve")
        await say(worker, db, clock, settings, "/approve")
        assert (
            await db.fetchval("select count(*) from replan_proposals where status = 'approved'")
            == 1
        )
        assert (await db.fetchrow("select estimated_days from courses"))["estimated_days"] == 15

    async def test_a_skip_effect_happens_once_after_a_crash(
        self,
        db,
        settings,
        clock,
        telemetry,
        alerter,
        planner,
        sessions,
        nudger,
        replanner,
        verifier,
        worker,
        model_client,
        search_adapter,
        monkeypatch,
    ):
        """MV-AC-12."""
        import wiser.faults

        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        owners = {"nudges": nudger, "replans": replanner, "verifier": verifier}
        armed, crashing = crashing_worker(
            db, settings, clock, telemetry, alerter, planner, sessions, owners
        )
        skip = {"verdict": "skip", "justification": "Off topic.", "core_ideas": ["a", "b", "c"]}
        await inject(db, clock, "/verify 2")
        clock.advance(seconds=settings.debounce_seconds + 1)
        await crashing.run_once()  # the command queues the grade step
        monkeypatch.setattr(
            wiser.faults.os, "_exit", lambda code: (_ for _ in ()).throw(SimulatedProcessDeath())
        )
        verifier._gateway._settings = armed
        model_client.script(str(TaskSlot.VERIFY_GRADE), skip)
        clock.advance(seconds=settings.debounce_seconds + 1)
        with pytest.raises(SimulatedProcessDeath):
            await crashing.run_once()
        monkeypatch.undo()
        verifier._gateway._settings = settings
        model_client.script(str(TaskSlot.VERIFY_GRADE), skip)
        clock.advance(seconds=settings.claim_lease_seconds + 1)
        await drive(worker, db, clock, settings=settings)
        assert await db.fetchval("select count(*) from read_list_items where not_recommended") == 1
        assert sum("Verdict: Skip" in b for b in await outbox_bodies(db)) == 1


# -------------------------------------------------- the remaining WR and MV


class TestRemainingCriteria:
    async def test_a_new_proposal_replaces_a_pending_one(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """WR-AC-6."""
        await seeded(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.REPLAN), draft(await spans(db)))
        await weekly(worker, db, clock, settings)
        # A week on, the seeded answers are out of the window (no weak topics)
        # and the cap leaves less room, so the second proposal compresses.
        remaining = sorted(p for p, d in (await spans(db)).items() if d > 5)
        model_client.script(
            str(TaskSlot.REPLAN),
            {
                "topics": [
                    {"position": p, "scheduled_day": 6 + i} for i, p in enumerate(remaining)
                ],
                "reinforce": [],
                "estimated_days": 5 + len(remaining) + 1,
                "explanation": "Compressed to fit the days left.",
            },
        )
        weekly_timer = (await pending_timers(db, kind="replan", purpose="weekly"))[0]
        clock.set(weekly_timer["due_at"] + timedelta(seconds=1))
        await weekly(worker, db, clock, settings)
        rows = await db.fetch("select status from replan_proposals order by id")
        assert [r["status"] for r in rows] == ["replaced", "pending"]

    async def test_the_course_completes_at_the_replanned_count(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """WR-AC-12. Seven planned, re-planned to six, complete after six."""
        await approve_course(
            worker, db, clock, settings, model_client, search_adapter, days=7, topics=3
        )
        await seed_progress(db, settings, now=clock.now(), sessions=2, band="wrong")
        current = await spans(db)
        remaining = {p: d for p, d in current.items() if d > 2}
        model_client.script(
            str(TaskSlot.REPLAN),
            {
                "topics": [{"position": p, "scheduled_day": d} for p, d in remaining.items()],
                "reinforce": [],
                "estimated_days": max(max(remaining.values()), 6),
                "explanation": "One session fewer.",
            },
        )
        await weekly(worker, db, clock, settings)
        await say(worker, db, clock, settings, "/approve")
        course = await db.fetchrow("select * from courses")
        assert (course["estimated_days"], course["first_estimated_days"]) == (6, 7)
        await seed_progress(db, settings, now=clock.now(), sessions=3, band="correct")
        await reach_checkin(worker, db, clock, settings)
        await run_session(worker, db, clock, settings, model_client, topic=3)
        assert await db.fetchval("select status from courses") == "completed"
        done = next(p for n, p in telemetry.events if n == str(Event.COURSE_COMPLETED))
        assert (done["planned_sessions"], done["first_planned_sessions"]) == (6, 7)
        assert done["replans_applied"] == 1

    async def test_a_weekly_message_inside_the_merge_window_is_summary_only(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """WR-AC-13's merge rule."""
        await approve_course(
            worker, db, clock, settings, model_client, search_adapter, days=14, topics=4
        )
        await reach_checkin(worker, db, clock, settings)
        await stall_to_pause(worker, db, clock, settings)
        model_client.script(
            str(TaskSlot.REPLAN), draft(await spans(db), taught_through=1, days=13, reinforce=())
        )
        await say(worker, db, clock, settings, "/resume")
        assert await db.fetchval("select trigger from replan_proposals") == "resume"
        due = clock.now() + timedelta(days=1)
        course = await db.fetchrow("select id from courses")
        await db.execute("update courses set next_weekly_at = $1", due)
        async with db.transaction() as conn:
            await insert_timer(
                conn,
                kind="replan",
                due_at=due,
                payload={"course_id": course["id"], "purpose": "weekly", "due": due.isoformat()},
                now=clock.now(),
            )
        clock.set(due + timedelta(seconds=1))
        await weekly(worker, db, clock, settings)
        message = next(b for b in await outbox_bodies(db) if "Your week in review" in b)
        assert "you had a re-plan a few days ago" in message
        assert len(model_client.calls_for(str(TaskSlot.REPLAN))) == 1

    async def test_replan_events_are_in_the_taxonomy_and_carry_no_content(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """WR-AC-18."""
        await seeded(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.REPLAN), draft(await spans(db)))
        await weekly(worker, db, clock, settings)
        await say(worker, db, clock, settings, "/approve")
        names = {str(e) for e in Event}
        replan = {"weekly_summary_sent", "replan_proposed", "replan_approved", "topic_reinforced"}
        seen = {n for n, _ in telemetry.events}
        assert replan <= seen
        for name, properties in telemetry.events:
            assert name in names
            assert not set(properties) & FORBIDDEN_PROPERTIES

    async def test_a_mixed_verdict_keeps_the_source_active(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """MV-AC-10."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(
            str(TaskSlot.VERIFY_GRADE),
            {
                "verdict": "mixed",
                "justification": "Useful but long.",
                "core_ideas": ["a", "b", "c"],
            },
        )
        await say(worker, db, clock, settings, "/verify 1")
        row = await db.fetchrow("select * from read_list_items where verdict is not null")
        assert (row["verdict"], row["not_recommended"]) == ("mixed", False)
        assert "Useful but long." in (await outbox_bodies(db))[-1]
        # No skip, so no alternatives and no pending pick.
        assert all("Alternatives for" not in b for b in await outbox_bodies(db))
        assert await db.fetchval("select pending_request from courses") is None

    async def test_verify_again_regrades(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """MV-AC-16."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        for verdict in ("worth_reading", "mixed"):
            model_client.script(
                str(TaskSlot.VERIFY_GRADE),
                {"verdict": verdict, "justification": "j", "core_ideas": ["a", "b", "c"]},
            )
        await say(worker, db, clock, settings, "/verify 1")
        await say(worker, db, clock, settings, "/verify 1 again")
        assert len(model_client.calls_for(str(TaskSlot.VERIFY_GRADE))) == 2
        assert await db.fetchval(
            "select verdict from read_list_items where verdict is not null"
        ) == ("mixed")


# ----------------------------------------------------------- P4-AC-6


class TestMigrationIsReversible:
    def test_0005_applies_reverses_and_applies_again(self, migrated_database):
        """Run against a scratch database, so the shared one is untouched."""
        base, _, _ = migrated_database.rpartition("/")
        name = f"wiser_migrate_{uuid.uuid4().hex[:8]}"
        admin = f"{base}/postgres"

        def psql(sql: str) -> None:
            import asyncio

            import asyncpg

            async def run():
                conn = await asyncpg.connect(admin)
                try:
                    await conn.execute(sql)
                finally:
                    await conn.close()

            asyncio.run(run())

        psql(f"create database {name}")
        try:
            env = dict(os.environ, WISER_DATABASE_URL=f"{base}/{name}")
            for step in (["upgrade", "head"], ["downgrade", "0004"], ["upgrade", "head"]):
                result = subprocess.run(
                    ["alembic", *step],
                    env=env,
                    cwd=BACKEND,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                assert result.returncode == 0, result.stderr
        finally:
            psql(f"drop database {name}")
