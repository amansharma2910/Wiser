"""Phase 3 operator commands, registered by wiser.cli.

A composition root like wiser.cli: it may construct the Google adapter
directly, which the processing core may not (slot-picker M11).

* ``connect-calendar`` and ``disconnect-calendar``: slot-picker M7, ADR 0015.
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

from wiser.calendar.base import FREEBUSY_SCOPE, CalendarError
from wiser.calendar.google import GoogleCalendarAdapter, run_loopback_flow
from wiser.calendar.tokens import TokenCipher, TokenCipherError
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
    delete_calendar_connection,
    insert_telegram_event,
    live_course,
    open_learning_session,
    save_calendar_connection,
    scope_spend,
)
from wiser.scheduler.service import Scheduler
from wiser.session import prompts as session_prompts
from wiser.session.schemas import GradeResult
from wiser.session.slots import SlotPicker
from wiser.telemetry.base import Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

GRADING_SET = Path(__file__).resolve().parents[2] / "evals" / "grading_set.json"
AGREEMENT_GATE = 17
# Voice-answers M15 and VA-AC-18: the ten spoken items, gate 8 of 10, the
# Phase 4 small-sample deviation from the PRD's 85 percent.
SPOKEN_AGREEMENT_GATE = 8


async def cmd_connect_calendar(args: argparse.Namespace, runtime) -> int:
    settings = runtime.settings
    if not (settings.google_client_id and settings.google_client_secret):
        print("Set WISER_GOOGLE_CLIENT_ID and WISER_GOOGLE_CLIENT_SECRET first.")
        return 1
    try:
        cipher = TokenCipher(settings.token_encryption_key)
    except TokenCipherError as exc:
        print(f"{exc}. Generate one with: wiser connect-calendar --generate-key")
        return 1
    print("Opening Google's consent screen. Grant access to your free and busy times only.")
    try:
        token = await run_loopback_flow(settings)
    except CalendarError as exc:
        print(f"Not connected: {exc}")
        return 1
    async with runtime.db.transaction() as conn:
        await save_calendar_connection(
            conn,
            ciphertext=cipher.encrypt(token),
            scope=FREEBUSY_SCOPE,
            user_type=args.user_type,
            now=runtime.clock.now(),
        )
    runtime.telemetry.emit(Event.CALENDAR_CONNECTED, {"user_type": args.user_type})
    print("Calendar connected. Check-ins will use your free time from the next pick.")
    return 0


async def cmd_disconnect_calendar(args: argparse.Namespace, runtime) -> int:
    """SP-AC-13. Revoked at Google and deleted here. A revoke that fails,
    for example on a token Google already revoked, still deletes the row:
    leaving a dead token behind would only trigger a reconnect message."""
    settings = runtime.settings
    async with runtime.db.acquire() as conn:
        row = await calendar_connection(conn)
    if row is None:
        print("No calendar is connected.")
        return 0
    try:
        token = TokenCipher(settings.token_encryption_key).decrypt(row["token_ciphertext"])
        adapter = GoogleCalendarAdapter(settings)
        try:
            await adapter.revoke(refresh_token=token)
        finally:
            await adapter.close()
    except (TokenCipherError, CalendarError, ValueError) as exc:
        print(
            f"Could not revoke at Google ({type(exc).__name__}); deleting the local token anyway."
        )
    async with runtime.db.transaction() as conn:
        await delete_calendar_connection(conn)
    runtime.telemetry.emit(Event.CALENDAR_DISCONNECTED, {"reason": "command"})
    print("Calendar disconnected. Check-ins use the fixed slot.")
    return 0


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
    for offset in range(1, 8):
        day = today + timedelta(days=offset)
        pick = await picker.pick_on(course, day, purpose="next")
        local = pick.at.astimezone(runtime.settings.tz)
        why = "" if pick.reason == "none" else f" ({pick.reason.replace('_', ' ')})"
        print(f"{local:%a %d %b %H:%M}  {pick.source}{why}")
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
    connect = sub.add_parser("connect-calendar", help="connect Google Calendar free and busy")
    connect.add_argument(
        "--user-type",
        default="personal",
        choices=["personal", "external_production"],
        help="which OAuth app type ADR 0015 allowed when the client was created",
    )
    connect.add_argument(
        "--generate-key", action="store_true", help="print a new WISER_TOKEN_ENCRYPTION_KEY"
    )
    sub.add_parser("disconnect-calendar", help="revoke and delete the calendar token")
    slots = sub.add_parser("next-slots", help="the next seven check-in picks and their source")
    slots.add_argument("--minutes", type=int, default=30, help="used when no course is live")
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
        "connect-calendar": (cmd_connect_calendar, False),
        "disconnect-calendar": (cmd_disconnect_calendar, False),
        "next-slots": (cmd_next_slots, True),
        "grade-eval": (cmd_grade_eval, True),
        "run-session": (cmd_run_session, True),
    }
