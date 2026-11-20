"""The handler: what a run actually does with its batch.

**This seam changed in Phase 2 and the change is the point.** Phase 1's
handler was a pure synchronous function, and its docstring said the purity was
what kept the worker's transaction boundaries obvious. ADR 0007 decision 4
converts it to async because planning needs model calls and page retrievals
inside a run.

The boundaries themselves have not moved. The outbox write, the timer write,
the domain writes, the event completion and the run record still commit as one
transaction, which is Phase 1's M8. What changed is what sits between them:
network I/O that can fail. Two things keep that safe rather than merely
convenient.

* Every durable change is still described rather than performed. The handler
  returns a ``RunOutcome`` and the worker applies it, so no write can escape
  the transaction. ADR 0007 decision 5 rejected handing the handler a
  connection for exactly this reason. Reads are permitted, and only reads.
* Vendor failures never leave this module. ADR 0007 decision 6: the planner
  catches them, records them on its own record and retries on its own
  schedule, so the event completes and its attempt budget is untouched.

Reply policy, unchanged from Phase 1 and worth restating because the manual
suite describes it two ways: **one reply per inbound message**. Manual test 10
step 9 requires exactly five replies for five drained messages, which a
per-batch reply cannot produce. Batching remains one run per burst.

A handler constructed with no planner behaves exactly as Phase 1 did. That is
not a convenience: it is what lets the worker be built without any vendor
credential, and it is what CP-AC-16 asserts has not changed.
"""

from __future__ import annotations

import re
import uuid
from datetime import timedelta

from wiser.clock import Clock
from wiser.logging import get_logger
from wiser.models import (
    EventKind,
    EventRecord,
    EventSource,
    MessageReason,
    OutboundMessage,
    RunOutcome,
    TimerRequest,
)
from wiser.planner.service import Planner

log = get_logger(__name__)

MAX_ECHO_LENGTH = 500
TIMER_COMMAND = re.compile(r"^/timer(?:\s+(\d+))?\s*$", re.IGNORECASE)
DEFAULT_TIMER_SECONDS = 60
CHECKIN_TIMER_KIND = "checkin"
# Timer kinds that exist only to exercise the scheduler produce no message.
SILENT_TIMER_KINDS = frozenset({"noop", "soak"})

VOICE_NOTE = (
    "Voice message received and saved. Voice answers are not supported yet, "
    "so please send text for now."
)
UNSUPPORTED_NOTE = "That message type is not supported yet. Please send text."


class Handler:
    def __init__(self, planner: Planner | None = None) -> None:
        self._planner = planner

    async def handle(
        self,
        events: list[EventRecord],
        *,
        clock: Clock,
        run_id: uuid.UUID | None = None,
        correlation_id: str | None = None,
    ) -> RunOutcome:
        outcome = RunOutcome()
        now = clock.now()

        if self._planner is None:
            for event in events:
                self._phase_one(event, outcome, now=now)
            return outcome

        ctx = self._planner.context(outcome, run_id=run_id, correlation_id=correlation_id)
        for event in events:
            # Events are handled in arrival order whichever way they route, so
            # a mixed batch answers the user's message in its place rather
            # than after the planning work. ADR 0007 decision 8 writes for the
            # mixed batch rather than against it.
            if await self._planner.takes(event, ctx) and await self._planner.handle(
                event, ctx, now=now
            ):
                continue
            self._phase_one(event, outcome, now=now)
        await self._planner.finish(ctx, now=now)
        return outcome

    # ------------------------------------------------- the Phase 1 behaviour

    def _phase_one(self, event: EventRecord, outcome: RunOutcome, *, now) -> None:
        if event.source is EventSource.INTERNAL:
            # A continuation with no planner to run it. Nothing to do, and
            # saying something would be worse than silence.
            log.warning("an internal event arrived with no planner configured")
            return
        if event.source is EventSource.TIMER:
            _handle_timer(event, outcome)
            return
        _handle_message(event, outcome, now=now)


def _handle_timer(event: EventRecord, outcome: RunOutcome) -> None:
    timer_kind = str(event.payload.get("timer_kind", "unknown"))
    if timer_kind in SILENT_TIMER_KINDS:
        return
    target = event.payload.get("payload", {}).get("target")
    if not target:
        return
    outcome.messages.append(
        OutboundMessage(
            target=str(target),
            body=f"Timer fired: {timer_kind}.",
            reason=MessageReason.REPLY,
        )
    )


def _handle_message(event: EventRecord, outcome: RunOutcome, *, now) -> None:
    if event.chat_id is None:
        return
    target = str(event.chat_id)

    if event.kind is EventKind.VOICE:
        # S1. The file_id is already persisted. The user is told why nothing
        # more happens, because silence is indistinguishable from a failure.
        outcome.messages.append(
            OutboundMessage(target=target, body=VOICE_NOTE, reason=MessageReason.REPLY)
        )
        return

    if event.kind is not EventKind.TEXT or event.text is None:
        outcome.messages.append(
            OutboundMessage(target=target, body=UNSUPPORTED_NOTE, reason=MessageReason.REPLY)
        )
        return

    command = TIMER_COMMAND.match(event.text.strip())
    if command:
        seconds = int(command.group(1) or DEFAULT_TIMER_SECONDS)
        outcome.timers.append(
            TimerRequest(
                kind=CHECKIN_TIMER_KIND,
                due_at=now + timedelta(seconds=seconds),
                payload={"target": target},
            )
        )
        outcome.messages.append(
            OutboundMessage(
                target=target,
                body=f"Timer set for {seconds} seconds from now.",
                reason=MessageReason.REPLY,
            )
        )
        return

    body = event.text
    if len(body) > MAX_ECHO_LENGTH:
        body = body[:MAX_ECHO_LENGTH] + "..."
    outcome.messages.append(
        OutboundMessage(target=target, body=f"Wiser received: {body}", reason=MessageReason.REPLY)
    )
