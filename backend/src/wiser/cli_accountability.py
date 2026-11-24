"""Phase 4 operator commands, registered by ``wiser.cli``.

Two kinds. The release gates of manual test 35 (``verify-eval`` and
``approval-eval``) and the advisory ``verify-intent-eval`` run a labelled set
in ``backend/evals`` through the real task slot with the owners' own prompts,
in the style of ``grade-eval``. The Should-level commands (``nudge-log``,
``replan-preview``, ``verify-source``) inspect or preview without sending or
storing anything.

A gate run against labels nobody has confirmed proves nothing, so the gate
commands exit 3 on an unconfirmed set unless ``--draft`` is passed.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from wiser.models import TaskSlot
from wiser.replan.service import APPROVAL_SYSTEM, ApprovalIntent, approval_prompt
from wiser.repository import live_course, scope_spend
from wiser.verifier.service import (
    GRADE_SYSTEM,
    INTENT_SYSTEM,
    Verdict,
    VerifyIntent,
    grade_prompt,
    intent_prompt,
)

EVALS = Path(__file__).resolve().parents[2] / "evals"
UNCONFIRMED = 3


def _load(path: Path, args: argparse.Namespace) -> dict | None:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("confirmed") and not args.draft:
        print(
            f"{path.name} is not confirmed. A person must confirm every label first "
            "(manual test 35). Pass --draft to run it anyway; the result is not a gate."
        )
        return None
    if not data.get("confirmed"):
        print(f"DRAFT RUN: {path.name} labels are not confirmed. This is not the gate.\n")
    return data


async def _cost(runtime, scope: str) -> Decimal:
    async with runtime.db.acquire() as conn:
        return await scope_spend(conn, scope)


def _scope(name: str) -> str:
    return f"{name}-{datetime.now(UTC):%Y%m%d%H%M%S}"


async def cmd_verify_eval(args: argparse.Namespace, runtime) -> int:
    """MV-AC-13. Exits 1 below the gate (8 of 10)."""
    data = _load(Path(args.set) if args.set else EVALS / "source_set.json", args)
    if data is None:
        return UNCONFIRMED
    scope = _scope("verify-eval")
    agree = 0
    for index, source in enumerate(data["sources"], start=1):
        result = await runtime.gateway.structured(
            TaskSlot.VERIFY_GRADE,
            schema=Verdict,
            system=GRADE_SYSTEM,
            prompt=grade_prompt(
                concept=source["concept"],
                level=source["level"],
                goal=source["goal"],
                minutes=source["minutes"],
                topic=source["topic"],
                title=source["title"],
                extract=source["extract"],
            ),
            budget_scope=scope,
            ceiling=Decimal(str(args.ceiling)),
        )
        match = result.verdict == source["label"]
        agree += int(match)
        flag = "agree" if match else "DISAGREE"
        print(
            f"\n{index}. {source['title']}: label {source['label']}, "
            f"grader {result.verdict}: {flag}"
        )
        print(f"   {result.justification}")
    gate = int(data.get("gate", 8))
    print(f"\nAgreement: {agree} of {len(data['sources'])} (gate {gate})")
    print(f"Cost: {await _cost(runtime, scope)} USD")
    return 0 if agree >= gate else 1


async def cmd_approval_eval(args: argparse.Namespace, runtime) -> int:
    """WR-AC-10. Exits 1 on any false approval; approve recall is reported."""
    data = _load(Path(args.set) if args.set else EVALS / "approval_set.json", args)
    if data is None:
        return UNCONFIRMED
    scope = _scope("approval-eval")
    false_approvals = 0
    approves = hits = 0
    for index, reply in enumerate(data["replies"], start=1):
        result = await runtime.gateway.structured(
            TaskSlot.APPROVAL_INTENT,
            schema=ApprovalIntent,
            system=APPROVAL_SYSTEM,
            prompt=approval_prompt(reply["text"]),
            budget_scope=scope,
            ceiling=Decimal(str(args.ceiling)),
        )
        label = reply["label"]
        if label == "approve":
            approves += 1
            hits += int(result.intent == "approve")
        elif result.intent == "approve":
            false_approvals += 1
            print(f"{index}. FALSE APPROVAL: {reply['text']!r} (label {label})")
        print(f"{index}. {reply['text']!r}: label {label}, classifier {result.intent}")
    print(f"\nFalse approvals: {false_approvals} (gate 0)")
    print(f"Approve recall: {hits} of {approves} (reported, not gated)")
    print(f"Cost: {await _cost(runtime, scope)} USD")
    return 0 if false_approvals == 0 else 1


async def cmd_verify_intent_eval(args: argparse.Namespace, runtime) -> int:
    """MV-AC-14, advisory: accuracy with false positives and misses listed."""
    data = _load(Path(args.set) if args.set else EVALS / "verify_intent_set.json", args)
    if data is None:
        return UNCONFIRMED
    scope = _scope("verify-intent-eval")
    listing = "\n".join(f"{i}. {title}" for i, title in enumerate(data["read_list"], start=1))
    right = 0
    for index, message in enumerate(data["messages"], start=1):
        result = await runtime.gateway.structured(
            TaskSlot.VERIFY_INTENT,
            schema=VerifyIntent,
            system=INTENT_SYSTEM,
            prompt=intent_prompt(listing, message["text"]),
            budget_scope=scope,
            ceiling=Decimal(str(args.ceiling)),
        )
        got = result.item if result.is_request else None
        ok = got == message["item"]
        right += int(ok)
        kind = "ok" if ok else ("FALSE POSITIVE" if message["item"] is None else "MISS")
        print(f"{index}. {message['text']!r}: expected {message['item']}, got {got}: {kind}")
    print(f"\nAccuracy: {right} of {len(data['messages'])} (advisory)")
    print(f"Cost: {await _cost(runtime, scope)} USD")
    return 0


async def cmd_nudge_log(args: argparse.Namespace, runtime) -> int:
    """Nudge-policy S2. Every nudge for a course, sent or dropped."""
    async with runtime.db.acquire() as conn:
        course_id = args.course
        if course_id is None:
            course = await live_course(conn)
            course_id = course.id if course else None
        if course_id is None:
            print("No live course. Pass --course.")
            return 1
        rows = await conn.fetch(
            "select * from nudges where course_id = $1 order by session_index, id", course_id
        )
    if not rows:
        print(f"No nudges for course {course_id}.")
        return 0
    for row in rows:
        state = (
            f"sent {row['sent_at']:%Y-%m-%d %H:%M}"
            if row["sent_at"]
            else f"DROPPED ({row['dropped_reason']})"
        )
        line = "model line" if row["model_line_used"] else "template only"
        print(
            f"session {row['session_index']} level {row['level']} [{row['policy_id']}, "
            f"{row['anchor_kind']}, anchor day {row['anchor_day']}]: {state}, {line}"
        )
    return 0


async def cmd_replan_preview(args: argparse.Namespace, runtime) -> int:
    """Weekly-replan S2. A re-plan for the live course, nothing sent."""
    report = await runtime.replans.preview(now=runtime.clock.now())
    print(json.dumps(report, indent=2, default=str))
    return 1 if "error" in report else 0


async def cmd_verify_source(args: argparse.Namespace, runtime) -> int:
    """Material-verifier S2. Grade one reading, nothing stored or sent."""
    report = await runtime.verifier.preview(args.item, now=runtime.clock.now())
    print(json.dumps(report, indent=2, default=str))
    return 1 if "error" in report else 0


def register(sub) -> dict:
    for name, help_text in (
        ("verify-eval", "MV-AC-13 gate: the labelled source set through the real grader"),
        ("approval-eval", "WR-AC-10 gate: the labelled replies through the approval classifier"),
        ("verify-intent-eval", "MV-AC-14, advisory: verify-request recognition accuracy"),
    ):
        parser = sub.add_parser(name, help=help_text)
        parser.add_argument("--set", default=None, help="defaults to the set in backend/evals")
        parser.add_argument("--ceiling", type=float, default=1.0, help="USD cap for one run")
        parser.add_argument(
            "--draft", action="store_true", help="run an unconfirmed set; never a gate result"
        )
    log = sub.add_parser("nudge-log", help="every nudge for a course, sent or dropped")
    log.add_argument("--course", type=int, default=None, help="defaults to the live course")
    sub.add_parser("replan-preview", help="generate a re-plan for the live course, nothing sent")
    source = sub.add_parser("verify-source", help="grade one reading, nothing stored or sent")
    source.add_argument("--item", type=int, required=True, help="the number /verify lists")
    return {
        "verify-eval": (cmd_verify_eval, True),
        "approval-eval": (cmd_approval_eval, True),
        "verify-intent-eval": (cmd_verify_intent_eval, True),
        "nudge-log": (cmd_nudge_log, False),
        "replan-preview": (cmd_replan_preview, True),
        "verify-source": (cmd_verify_source, True),
    }
