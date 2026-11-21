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

**Phase 3 puts a router here** (ADR 0011 decision 1). Ownership is decided
once, in this order: a continuation goes to the machine named in its
``owner``; a timer goes by its kind (``planner``, ``session``, anything else to
Phase 1); text goes to the planner while a planner session is open, otherwise
to the session engine while a course is live, otherwise to the planner, which
may start a course, and then to Phase 1. No machine claims an event the
router did not assign it, and an event whose owner is missing is logged as a
routing error rather than quietly swallowed (SE-AC-10).
"""

from __future__ import annotations

import re
import uuid
from datetime import timedelta

from wiser.clock import Clock
from wiser.logging import get_logger
from wiser.models import (
    ContinuationOwner,
    EventKind,
    EventRecord,
    EventSource,
    MessageReason,
    OutboundMessage,
    RunOutcome,
    TimerRequest,
)
from wiser.planner.service import PLANNER_TIMER_KIND, Planner
from wiser.session.service import SessionEngine
from wiser.session.state import SESSION_TIMER_KIND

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
    def __init__(
        self, planner: Planner | None = None, sessions: SessionEngine | None = None
    ) -> None:
        self._planner = planner
        self._sessions = sessions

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
        sctx = (
            self._sessions.context(outcome, run_id=run_id, correlation_id=correlation_id)
            if self._sessions is not None
            else None
        )
        for event in events:
            # Events are handled in arrival order whichever way they route, so
            # a mixed batch answers the user's message in its place rather
            # than after the planning work. ADR 0007 decision 8 writes for the
            # mixed batch rather than against it.
            owner = await self._route(event, ctx, sctx)
            if owner == "planner" and await self._planner.handle(event, ctx, now=now):
                continue
            if owner == "session" and self._sessions is not None and sctx is not None:
                if await self._sessions.handle(event, sctx, now=now):
                    continue
            if owner == "unrouted":
                log.error(
                    "routing error: an event has no machine to own it",
                    extra={"event_id": event.id, "event_source": str(event.source)},
                )
                continue
            self._phase_one(event, outcome, now=now)
        await self._planner.finish(ctx, now=now)
        if self._sessions is not None and sctx is not None:
            await self._sessions.finish(sctx, now=now)
        return outcome

    async def _route(self, event: EventRecord, ctx, sctx) -> str:
        """ADR 0011 decision 1. Returns planner, session, phase_one or unrouted."""
        assert self._planner is not None  # noqa: S101  the caller checked
        if event.source is EventSource.INTERNAL:
            owner = event.payload.get("owner") or str(ContinuationOwner.PLANNER)
            if owner == str(ContinuationOwner.PLANNER):
                return "planner"
            if owner == str(ContinuationOwner.SESSION) and self._sessions is not None:
                return "session"
            return "unrouted"
        if event.source is EventSource.TIMER:
            kind = str(event.payload.get("timer_kind"))
            if kind == PLANNER_TIMER_KIND:
                return "planner"
            if kind == SESSION_TIMER_KIND:
                return "session" if self._sessions is not None else "unrouted"
            return "phase_one"
        text = (event.text or "").strip()
        if text.lower().startswith(("/timer",)):
            return "phase_one"
        if await self._planner.has_open_session(ctx):
            return "planner" if await self._planner.takes(event, ctx) else "phase_one"
        if (
            self._sessions is not None
            and sctx is not None
            and await self._sessions.takes(event, sctx)
        ):
            return "session"
        return "planner" if await self._planner.takes(event, ctx) else "phase_one"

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
