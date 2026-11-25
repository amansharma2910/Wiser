"""Phase 3 operator commands, registered by wiser.cli.

A composition root like wiser.cli: it may construct the Google adapter
directly, which the processing core may not (slot-picker M11).

* The calendar is connected from the dashboard since ADR 0023, so the
  ``connect-calendar`` and ``disconnect-calendar`` commands are gone.
* ``next-slots``: slot-picker S2, the next seven picks with their source.
* ``grade-eval``: quiz-engine S3, a Must since qa-mode, and the release gate
  QE-AC-12 (17 of 20 hand-labelled answers in agreement).
* ``run-session``: session-engine S3, one session end to end without Telegram.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from wiser.calendar.base import CalendarConnection, CalendarError
from wiser.models import (
    CourseRecord,
    CourseStatus,
    EventKind,
    GradeBand,
    NormalisedUpdate,
    TaskSlot,
)
from wiser.repository import (
    calendar_connection,
    insert_telegram_event,
    live_course,
    open_learning_session,
    scope_spend,
)
from wiser.scheduler.service import Scheduler
from wiser.session import prompts as session_prompts
from wiser.session.schemas import GradeResult
from wiser.session.slots import SlotPicker
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

GRADING_SET = Path(__file__).resolve().parents[2] / "evals" / "grading_set.json"
AGREEMENT_GATE = 17
# Voice-answers M15 and VA-AC-18: the ten spoken items, gate 8 of 10, the
# Phase 4 small-sample deviation from the PRD's 85 percent.
SPOKEN_AGREEMENT_GATE = 8


async def cmd_dev_seed_progress(args: argparse.Namespace, runtime) -> int:
    """Weekly-replan QA test aid. Refused in production (WR-AC-19)."""
    from wiser.dev_seed import SeedRefusedError, seed_progress

    try:
        report = await seed_progress(
            runtime.db,
            runtime.settings,
            now=runtime.clock.now(),
            sessions=args.sessions,
            band=args.band,
            course_id=args.course,
        )
    except SeedRefusedError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


async def cmd_next_slots(args: argparse.Namespace, runtime) -> int:
    """Slot-picker S2. The next seven picks, each with its source."""
    async with runtime.db.acquire() as conn:
        course = await live_course(conn)
    course = course or _stand_in_course(args.minutes)
    picker = SlotPicker(
        db=runtime.db,
        settings=runtime.settings,
        clock=runtime.clock,
        telemetry=runtime.telemetry,
        calendar=runtime.calendar,
    )
    today = runtime.clock.now().astimezone(runtime.settings.tz).date()
    if args.record_fixture:
        return await _record_fixture(runtime, today + timedelta(days=1), Path(args.record_fixture))
    for offset in range(1, 8):
        day = today + timedelta(days=offset)
        pick = await picker.pick_on(course, day, purpose="next")
        local = pick.at.astimezone(runtime.settings.tz)
        why = "" if pick.reason == "none" else f" ({pick.reason.replace('_', ' ')})"
        print(f"{local:%a %d %b %H:%M}  {pick.source}{why}")
    return 0


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


async def _record_fixture(runtime, day: date, path: Path) -> int:
    """DA-AC-19. A real Composio payload for the contract test, with the
    account identifiers redacted. Only busy start and end times are in it."""
    calendar = runtime.calendar
    if calendar is None or not hasattr(calendar, "raw_free_busy"):
        print("No Composio calendar is configured.")
        return 2
    async with runtime.db.acquire() as conn:
        row = await calendar_connection(conn)
    if row is None or not row["connected_account_id"]:
        print("The calendar is not connected. Connect it from the dashboard first.")
        return 2
    connection = CalendarConnection(
        account_id=row["connected_account_id"],
        user_id=row["composio_user_id"] or runtime.settings.composio_user_id,
    )
    tz = runtime.settings.tz
    start = datetime.combine(day, runtime.settings.checkin_window_start, tzinfo=tz)
    end = datetime.combine(day, runtime.settings.checkin_window_end, tzinfo=tz)
    try:
        body = await calendar.raw_free_busy(
            connection=connection,
            start=start,
            end=end,
            calendars=tuple(row["busy_calendars"] or ()) or ("primary",),
        )
    except CalendarError as exc:
        print(f"The free and busy query failed: {exc}")
        return 1
    _write(path, json.dumps(body, indent=2) + "\n")
    print(f"Wrote {path}")
    return 0


async def cmd_grade_eval(args: argparse.Namespace, runtime) -> int:
    """QE-AC-12 and PRD section 8.2. The hand-labelled set through the real
    grader, with agreement by band. Exits 1 below the gate."""
    path = Path(args.set) if args.set else GRADING_SET
    spoken = bool(getattr(args, "spoken", False))
    items = [
        item
        for item in json.loads(path.read_text(encoding="utf-8"))["answers"]
        if bool(item.get("spoken")) == spoken
    ]
    gate = SPOKEN_AGREEMENT_GATE if spoken else AGREEMENT_GATE
    scope = f"grade-eval-{datetime.now(UTC):%Y%m%d%H%M%S}"
    agree = 0
    by_band: dict[str, list[int]] = {band.value: [0, 0] for band in GradeBand}
    for index, item in enumerate(items, start=1):
        result = await runtime.gateway.structured(
            TaskSlot.QUIZ_GRADING,
            schema=GradeResult,
            system=session_prompts.GRADING_SYSTEM,
            prompt=session_prompts.grading_prompt(
                question=item["question"],
                rubric=item["rubric"],
                model_answer=item["model_answer"],
                answer=item["answer"],
            ),
            budget_scope=scope,
            ceiling=Decimal(str(args.ceiling)),
        )
        match = result.band == item["label"]
        agree += int(match)
        by_band[item["label"]][1] += 1
        by_band[item["label"]][0] += int(match)
        flag = "agree" if match else "DISAGREE"
        print(f"\n{index}. label {item['label']}, grader {result.band}: {flag}")
        print(f"   {result.feedback}")
    async with runtime.db.acquire() as conn:
        cost = await scope_spend(conn, scope)
    print(f"\nAgreement: {agree} of {len(items)} (gate {gate} of {len(items)})")
    for band, (hits, total) in by_band.items():
        print(f"  {band}: {hits} of {total}")
    print(f"Cost: {cost} USD")
    return 0 if agree >= gate else 1


async def cmd_run_session(args: argparse.Namespace, runtime) -> int:
    """Session-engine S3. The next check-in brought forward to now, then
    the real worker, with answers typed at the terminal."""
    settings = runtime.settings.model_copy(update={"debounce_seconds": 0})
    worker = Worker(
        runtime.db,
        settings=settings,
        clock=runtime.clock,
        telemetry=runtime.telemetry,
        alerter=runtime.alerter,
        handler=Handler(runtime.planner, runtime.sessions, **runtime.owners()).handle,
    )
    scheduler = Scheduler(
        runtime.db, settings=settings, clock=runtime.clock, telemetry=runtime.telemetry
    )
    async with runtime.db.acquire() as conn:
        course = await live_course(conn)
        sent = await conn.fetchval("select coalesce(max(id), 0) from outbox")
    if course is None or course.chat_id is None:
        print("No live course. Plan one first (wiser plan-course).")
        return 1
    async with runtime.db.transaction() as conn:
        moved = await conn.execute(
            "update timers set due_at = $1 where status = 'pending' and kind = 'session' "
            "and (payload ->> 'course_id')::bigint = $2 "
            "and payload ->> 'purpose' in ('checkin', 'reminder')",
            runtime.clock.now(),
            course.id,
        )
    if moved == "UPDATE 0":
        print("No check-in is scheduled, so nothing to bring forward.")
    update_id = int(datetime.now(UTC).timestamp())
    for _cycle in range(args.max_cycles):
        await scheduler.fire_due_timers(runtime.clock.now())
        await worker.run_once()
        async with runtime.db.acquire() as conn:
            rows = await conn.fetch("select id, body from outbox where id > $1 order by id", sent)
            session = await open_learning_session(conn, course.id)
        for row in rows:
            print(f"\n--- wiser ---\n{row['body']}")
            sent = max(sent, row["id"])
        if session is None and rows:
            print("\nThe session is closed.")
            return 0
        if session is not None and session.step.value in {"checkin", "question"}:
            # Off the event loop, so a waiting prompt never blocks the pool.
            reply = (await asyncio.to_thread(input, "\n--- you ---\n> ")).strip()
            if reply in {"/quit", "/exit"}:
                return 0
            update_id += 1
            async with runtime.db.transaction() as conn:
                await insert_telegram_event(
                    conn,
                    NormalisedUpdate(
                        update_id=update_id,
                        chat_id=course.chat_id,
                        sender_id=course.chat_id,
                        kind=EventKind.TEXT,
                        text=reply,
                        raw={"update_id": update_id},
                    ),
                    correlation_id=f"cli-session-{update_id}",
                    now=runtime.clock.now(),
                )
    print("\nreached the cycle limit")
    return 1


def _stand_in_course(minutes: int) -> CourseRecord:
    today = date.today()
    return CourseRecord(
        id=0,
        budget_scope="next-slots",
        concept="",
        level="",
        goal="",
        minutes_per_day=minutes,
        start_date=today,
        estimated_end_date=today,
        estimated_days=7,
        status=CourseStatus.ACTIVE,
        syllabus_version=1,
    )


def register(sub) -> dict:
    slots = sub.add_parser("next-slots", help="the next seven check-in picks and their source")
    slots.add_argument("--minutes", type=int, default=30, help="used when no course is live")
    slots.add_argument(
        "--record-fixture",
        default=None,
        help="write tomorrow's raw free and busy response, ids redacted, to this path (DA-AC-19)",
    )
    grade = sub.add_parser("grade-eval", help="run the labelled grading set through the grader")
    grade.add_argument("--set", default=None, help=f"defaults to {GRADING_SET}")
    grade.add_argument("--ceiling", type=float, default=1.0, help="USD cap for one run")
    grade.add_argument(
        "--spoken",
        action="store_true",
        help="run only the items tagged spoken, against the voice gate (VA-AC-18)",
    )
    run = sub.add_parser("run-session", help="run the next session at the terminal")
    run.add_argument("--max-cycles", type=int, default=200)
    seed = sub.add_parser(
        "dev-seed-progress", help="dev only: mark past sessions completed to reach a weekly message"
    )
    seed.add_argument("--course", type=int, default=None, help="defaults to the live course")
    seed.add_argument("--sessions", type=int, default=7)
    seed.add_argument("--band", default="wrong", choices=["correct", "partial", "wrong"])
    return {
        "dev-seed-progress": (cmd_dev_seed_progress, False),
        "next-slots": (cmd_next_slots, True),
        "grade-eval": (cmd_grade_eval, True),
        "run-session": (cmd_run_session, True),
    }
