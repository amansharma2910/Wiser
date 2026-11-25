"""Operator commands.

These exist because the manual test suite in
docs/user_testing_documentation.md calls for them by name: an update
injection command for test 2 in polling mode, a timer seeding command for the
test 5 soak, and the S5 drain for test 10.

The CLI is a composition root, like wiser.run. It may construct adapters
directly; the four modules may not.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from datetime import UTC, datetime, timedelta

from wiser.calendar.tokens import TokenCipher
from wiser.cli_accountability import register as register_accountability
from wiser.cli_learning import register as register_learning
from wiser.cli_surfaces import register as register_surfaces
from wiser.factories import build_channel
from wiser.gateway.fake import FakeModelClient
from wiser.ingest import Ingestor
from wiser.logging import configure_logging, get_logger
from wiser.models import EventKind, NormalisedUpdate, ResearchUsage, TaskSlot, Transport
from wiser.repository import (
    count_pending_timers,
    health_counts,
    insert_telegram_event,
    insert_timer,
    live_course,
    open_planner_session,
    scope_spend,
    spend_by_day,
    spend_by_scope,
)
from wiser.runtime import build_runtime
from wiser.transport.drain import WebhookDrain
from wiser.transport.polling import PollingTransport
from wiser.verify import LiveVerifier, render
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

log = get_logger(__name__)


async def _with_runtime(fn, *, planner: bool = False):
    """Most operator commands have no use for a planner.

    Building one can refuse to start, by ADR 0008 in production with no model
    key and by ADR 0010 with an unwritable course directory. Neither should
    stop an operator reading the inbox depth, so the planner is opt in here
    and opt out nowhere else.
    """
    runtime = await build_runtime(planner=planner)
    try:
        return await fn(runtime)
    finally:
        await runtime.aclose()


# ------------------------------------------------------------------ commands


async def cmd_health(args: argparse.Namespace) -> int:
    async def run(runtime):
        now = runtime.clock.now()
        async with runtime.db.acquire() as conn:
            counts = await health_counts(conn, now=now)
        print(json.dumps(counts, indent=2))
        return 0

    return await _with_runtime(run)


async def cmd_inject_update(args: argparse.Namespace) -> int:
    """Feed one raw update straight into the ingest path.

    Manual test 2 uses this in polling mode, where there is no HTTP endpoint
    to post a replay to. It goes through exactly the same ingest code as both
    transports, so a replay here proves the same deduplication.
    """

    async def run(runtime):
        raw = json.loads(args.payload) if args.payload != "-" else json.load(sys.stdin)
        adapter = build_channel(runtime.settings)
        try:
            update = adapter.normalise(raw)
            if update is None:
                print("payload is not a Telegram update", file=sys.stderr)
                return 1
            ingestor = Ingestor(
                runtime.db,
                settings=runtime.settings,
                clock=runtime.clock,
                telemetry=runtime.telemetry,
            )
            for _ in range(args.times):
                result = await ingestor.ingest_committed(update, transport=Transport.POLLING)
                print(json.dumps({"outcome": str(result.outcome), "event_id": result.event_id}))
        finally:
            await adapter.close()
        return 0

    return await _with_runtime(run)


async def cmd_seed_timers(args: argparse.Namespace) -> int:
    """Seed the manual test 5 soak: N timers spread across a window."""

    async def run(runtime):
        now = runtime.clock.now()
        span = timedelta(hours=args.hours)
        step = span / max(args.count, 1)
        async with runtime.db.transaction() as conn:
            for index in range(args.count):
                await insert_timer(
                    conn,
                    kind=args.kind,
                    due_at=now + step * (index + 1),
                    payload={"seed_index": index},
                    correlation_id=f"seed-{index}",
                    now=now,
                )
            pending = await count_pending_timers(conn)
        print(json.dumps({"seeded": args.count, "pending_timers": pending}))
        return 0

    return await _with_runtime(run)


async def cmd_verify_live(args: argparse.Namespace) -> int:
    """Assisted verification against the real Bot API.

    The agent must already be running, because this observes the database
    rather than processing anything itself.
    """

    async def run(runtime):
        adapter = build_channel(runtime.settings)
        try:
            verifier = LiveVerifier(
                runtime.db,
                adapter,
                settings=runtime.settings,
                clock=runtime.clock,
                timeout_seconds=args.timeout,
            )
            report = await verifier.run()
            render(report)
            return 0 if report.passed else 1
        finally:
            await adapter.close()

    return await _with_runtime(run)


async def cmd_timer_report(args: argparse.Namespace) -> int:
    """Measure real-clock timer accuracy against the 5 minute target.

    The automated suite proves the arithmetic with a compressed clock. This
    measures the real event loop, which is the other half of the strategy QA
    section 12.3 describes, and is what manual test 5 step 3 asks for.
    """

    async def run(runtime):
        async with runtime.db.acquire() as conn:
            row = await conn.fetchrow(
                """
                select
                    count(*) filter (where status = 'fired') as fired,
                    count(*) filter (where status = 'pending') as pending,
                    max(extract(epoch from (fired_at - due_at))) as max_lateness_s,
                    avg(extract(epoch from (fired_at - due_at))) as avg_lateness_s,
                    min(extract(epoch from (fired_at - due_at))) as min_lateness_s
                from timers
                where kind = $1
                """,
                args.kind,
            )
        report = {
            "kind": args.kind,
            "fired": row["fired"],
            "pending": row["pending"],
            "max_lateness_s": round(float(row["max_lateness_s"] or 0), 3),
            "avg_lateness_s": round(float(row["avg_lateness_s"] or 0), 3),
            "min_lateness_s": round(float(row["min_lateness_s"] or 0), 3),
            "target_s": 300,
        }
        report["passes"] = (
            report["pending"] == 0
            and report["fired"] > 0
            and report["min_lateness_s"] >= 0
            and report["max_lateness_s"] < report["target_s"]
        )
        print(json.dumps(report, indent=2))
        return 0 if report["passes"] else 1

    return await _with_runtime(run)


async def cmd_drain_webhook(args: argparse.Namespace) -> int:
    """The S5 procedure, end to end."""

    async def run(runtime):
        adapter = build_channel(runtime.settings)
        try:
            ingestor = Ingestor(
                runtime.db,
                settings=runtime.settings,
                clock=runtime.clock,
                telemetry=runtime.telemetry,
            )
            polling = PollingTransport(
                adapter,
                db=runtime.db,
                ingestor=ingestor,
                settings=runtime.settings,
                clock=runtime.clock,
            )
            drain = WebhookDrain(adapter, polling=polling, telemetry=runtime.telemetry)
            restore = None if args.no_restore else (args.url or runtime.settings.webhook_url)
            report = await drain.run(
                webhook_url=restore,
                secret_token=runtime.settings.webhook_secret_token or None,
                trigger="manual",
            )
            print(
                json.dumps(
                    {
                        "pending_before": report.pending_before,
                        "drained": report.drained,
                        "accepted": report.accepted,
                        "duplicates": report.duplicates,
                        "rejected": report.rejected,
                        "webhook_restored": report.webhook_restored,
                    },
                    indent=2,
                )
            )
        finally:
            await adapter.close()
        return 0

    return await _with_runtime(run)


async def cmd_webhook_info(args: argparse.Namespace) -> int:
    async def run(runtime):
        adapter = build_channel(runtime.settings)
        try:
            health = await adapter.transport_health()
            print(
                json.dumps(
                    {
                        "healthy": health.healthy,
                        "url_configured": health.url_configured,
                        "pending_update_count": health.pending_count,
                        "last_error_at": (
                            health.last_error_at.isoformat() if health.last_error_at else None
                        ),
                        "last_error_message": health.last_error_message,
                    },
                    indent=2,
                )
            )
        finally:
            await adapter.close()
        return 0

    return await _with_runtime(run)


async def cmd_set_webhook(args: argparse.Namespace) -> int:
    async def run(runtime):
        adapter = build_channel(runtime.settings)
        try:
            url = args.url or runtime.settings.webhook_url
            if not url:
                print("no webhook URL given or configured", file=sys.stderr)
                return 1
            await adapter.set_webhook(
                url, secret_token=runtime.settings.webhook_secret_token or None
            )
            print(json.dumps({"webhook": url}))
        finally:
            await adapter.close()
        return 0

    return await _with_runtime(run)


async def cmd_delete_webhook(args: argparse.Namespace) -> int:
    async def run(runtime):
        adapter = build_channel(runtime.settings)
        try:
            await adapter.delete_webhook(drop_pending_updates=args.drop_pending)
            print(json.dumps({"deleted": True, "dropped_pending": args.drop_pending}))
        finally:
            await adapter.close()
        return 0

    return await _with_runtime(run)


async def cmd_spend(args: argparse.Namespace) -> int:
    """S4 of the model gateway plan. Cost without SQL."""

    async def run(runtime):
        async with runtime.db.acquire() as conn:
            days = await spend_by_day(conn, now=runtime.clock.now(), days=args.days)
            scopes = await spend_by_scope(conn)
        report = {
            "by_day": [
                {
                    "day": row["day"].date().isoformat(),
                    "calls": row["calls"],
                    "tokens_in": row["tokens_in"],
                    "tokens_out": row["tokens_out"],
                    "cost_usd": float(row["cost_usd"] or 0),
                    "unpriced_calls": row["unpriced"],
                }
                for row in days
            ],
            "by_scope": [
                {
                    "budget_scope": row["budget_scope"],
                    "course_id": row["course_id"],
                    "calls": row["calls"],
                    "cost_usd": float(row["cost_usd"] or 0),
                    "unpriced_calls": row["unpriced"],
                }
                for row in scopes
            ],
        }
        report["note"] = (
            "unpriced_calls are calls the provider reported no cost for and the local "
            "price table could not price. They are excluded from the totals, which "
            "therefore understate rather than invent."
        )
        print(json.dumps(report, indent=2))
        return 0

    return await _with_runtime(run)


async def cmd_research(args: argparse.Namespace) -> int:
    """S4 of the material researcher plan. Tune queries and bands without Telegram."""

    async def run(runtime):
        researcher = runtime.planner.researcher
        usage = ResearchUsage()
        outcome = await researcher.research_topic(
            course_id="cli",
            budget_scope=f"cli-{uuid.uuid4().hex[:8]}",
            topic_index=1,
            topic_title=args.topic or args.concept,
            concept=args.concept,
            level=args.level,
            goal=args.goal,
            usage=usage,
            seen=set(),
            domain_counts={},
        )
        print(
            json.dumps(
                {
                    "adapter": researcher.adapter_name,
                    "bands": {
                        "accept_margin": runtime.settings.relevance_accept_margin,
                        "reject_margin": runtime.settings.relevance_reject_margin,
                        "floor": runtime.settings.relevance_floor,
                    },
                    "usage": {
                        "searches": usage.searches,
                        "retrievals": usage.retrievals,
                        "judgements": usage.judgements,
                    },
                    "unsourced_reason": outcome.unsourced_reason,
                    "items": [
                        {
                            "url": item.url,
                            "title": item.title,
                            "score": item.score,
                            "score_relative": item.score_relative,
                            "decision": str(item.decision),
                            "judge": str(item.judge),
                            "reason": item.reason,
                            "extract_chars": len(item.extract or ""),
                            "truncated": item.extract_truncated,
                        }
                        for item in outcome.items
                    ],
                },
                indent=2,
            )
        )
        return 0

    return await _with_runtime(run, planner=True)


async def cmd_plan_course(args: argparse.Namespace) -> int:
    """S4 of the course planner plan. A whole course, no Telegram.

    This drives the real worker against the real database, so what it
    exercises is the step machine rather than a parallel implementation of
    it. The only things it stands in for are the person and the channel.
    """

    async def run(runtime):
        settings = runtime.settings.model_copy(update={"debounce_seconds": 0})
        worker = Worker(
            runtime.db,
            settings=settings,
            clock=runtime.clock,
            telemetry=runtime.telemetry,
            alerter=runtime.alerter,
            handler=Handler(runtime.planner, runtime.sessions, **runtime.owners()).handle,
        )
        chat_id = args.chat_id
        update_id = int(datetime.now(UTC).timestamp())
        answers = [args.concept, args.level, args.goal, str(args.minutes)]
        if args.oversize_path:
            answers.append(args.oversize_path)
        answers.append("/approve")
        sent = 0

        # Without a key the model is the fake, and an unscripted reading of
        # the minutes answer synthesises understood=False, so intake would
        # ask the same question until the answers ran out. The harness knows
        # the one answer it is about to give, so it scripts that reading.
        client = getattr(runtime.gateway, "_client", None)
        if isinstance(client, FakeModelClient):
            client.script(
                str(TaskSlot.INTAKE_MINUTES), {"minutes": args.minutes, "understood": True}
            )

        async def inject(text: str) -> None:
            nonlocal update_id
            update_id += 1
            async with runtime.db.transaction() as conn:
                await insert_telegram_event(
                    conn,
                    NormalisedUpdate(
                        update_id=update_id,
                        chat_id=chat_id,
                        sender_id=chat_id,
                        kind=EventKind.TEXT,
                        text=text,
                        raw={"update_id": update_id},
                    ),
                    correlation_id=f"cli-{update_id}",
                    now=runtime.clock.now(),
                )

        await inject("/setup")
        for _cycle in range(args.max_cycles):
            await worker.run_once()
            async with runtime.db.acquire() as conn:
                rows = await conn.fetch(
                    "select id, body from outbox where id > $1 order by id", sent
                )
                session = await open_planner_session(conn)
            for row in rows:
                print(f"\n--- wiser ---\n{row['body']}")
                sent = max(sent, row["id"])
            if session is None:
                break
            if session.status.value in {"approved", "abandoned", "expired", "failed"}:
                break
            waiting = session.step.value in {
                "collect_intake",
                "await_length_choice",
                "await_approval",
            }
            if waiting and answers:
                reply = answers.pop(0)
                print(f"\n--- you ---\n{reply}")
                await inject(reply)
            elif waiting:
                print("\nwaiting on a reply the harness does not have; stopping")
                break
        else:
            print("\nreached the cycle limit without finishing")

        async with runtime.db.acquire() as conn:
            course = await live_course(conn)
            spend = await scope_spend(conn, course.budget_scope) if course else None
        print(
            "\n"
            + json.dumps(
                {
                    "course_id": course.id if course else None,
                    "status": str(course.status) if course else None,
                    "markdown_path": course.markdown_path if course else None,
                    "estimated_days": course.estimated_days if course else None,
                    "active_days": course.active_days if course else None,
                    "spend_usd": float(spend) if spend is not None else None,
                },
                indent=2,
            )
        )
        return 0 if course else 1

    return await _with_runtime(run, planner=True)


def cmd_run(args: argparse.Namespace) -> int:
    from wiser.run import main as run_main

    run_main()
    return 0


# -------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wiser", description="Wiser operator commands")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="print inbox, outbox and timer depths")
    sub.add_parser("run", help="run every module in one process")

    inject = sub.add_parser("inject-update", help="feed one raw update into the ingest path")
    inject.add_argument("payload", help="a JSON update, or - to read stdin")
    inject.add_argument("--times", type=int, default=1, help="replay count, for AC-2")

    seed = sub.add_parser("seed-timers", help="seed timers for the accuracy soak")
    seed.add_argument("--count", type=int, default=50)
    seed.add_argument("--hours", type=float, default=24.0)
    seed.add_argument("--kind", default="soak", help="soak timers produce no message")

    verify = sub.add_parser("verify-live", help="assisted verification against the real Bot API")
    verify.add_argument("--timeout", type=int, default=120, help="seconds to wait for your message")

    report = sub.add_parser("timer-report", help="real-clock timer accuracy, for the soak")
    report.add_argument("--kind", default="soak", help="timer kind to measure")

    drain = sub.add_parser("drain-webhook", help="run the S5 drain procedure")
    drain.add_argument("--url", default=None, help="webhook URL to restore afterwards")
    drain.add_argument("--no-restore", action="store_true", help="leave polling enabled")

    sub.add_parser("webhook-info", help="inbound transport health")

    spend = sub.add_parser("spend", help="model spend by day and by course")
    spend.add_argument("--days", type=int, default=30)

    research = sub.add_parser("research", help="run one research pass and print the read list")
    research.add_argument("--concept", required=True)
    research.add_argument("--topic", default=None, help="defaults to the concept")
    research.add_argument("--level", default="beginner")
    research.add_argument("--goal", default="understand the basics")

    plan = sub.add_parser("plan-course", help="plan a course end to end without Telegram")
    plan.add_argument("--concept", required=True)
    plan.add_argument("--level", default="beginner")
    plan.add_argument("--goal", default="understand the basics")
    plan.add_argument("--minutes", type=int, default=20)
    plan.add_argument(
        "--oversize-path",
        default=None,
        choices=["narrow", "split", "proceed"],
        help="the answer to give if the length warning appears",
    )
    plan.add_argument("--chat-id", type=int, default=0, help="the chat replies are addressed to")
    plan.add_argument("--max-cycles", type=int, default=60)

    set_hook = sub.add_parser("set-webhook", help="register the webhook")
    set_hook.add_argument("--url", default=None)

    del_hook = sub.add_parser("delete-webhook", help="remove the webhook")
    del_hook.add_argument(
        "--drop-pending",
        action="store_true",
        help="discard queued updates. Never use this during a drain.",
    )
    _LEARNING_COMMANDS.update(register_learning(sub))
    _LEARNING_COMMANDS.update(register_accountability(sub))
    _ASYNC_COMMANDS.update(register_surfaces(sub))
    return parser


# Phase 3, registered from wiser.cli_learning: name -> (command, needs planner).
_LEARNING_COMMANDS: dict = {}


_ASYNC_COMMANDS = {
    "health": cmd_health,
    "inject-update": cmd_inject_update,
    "seed-timers": cmd_seed_timers,
    "verify-live": cmd_verify_live,
    "timer-report": cmd_timer_report,
    "drain-webhook": cmd_drain_webhook,
    "webhook-info": cmd_webhook_info,
    "set-webhook": cmd_set_webhook,
    "delete-webhook": cmd_delete_webhook,
    "spend": cmd_spend,
    "research": cmd_research,
    "plan-course": cmd_plan_course,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging("INFO", stream=sys.stderr)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "connect-calendar" and args.generate_key:
        print(TokenCipher.generate_key())
        return 0
    if args.command in _LEARNING_COMMANDS:
        command, needs_planner = _LEARNING_COMMANDS[args.command]
        return asyncio.run(
            _with_runtime(lambda runtime: command(args, runtime), planner=needs_planner)
        )
    return asyncio.run(_ASYNC_COMMANDS[args.command](args))


if __name__ == "__main__":
    raise SystemExit(main())
