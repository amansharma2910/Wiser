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

**Phase 4 adds three owners** (ADR 0017): ``nudge``, ``replan`` and
``verifier``, each with a timer kind and continuations of its own. A timer of
any kind not named below is now a routing error rather than Phase 1's
(decision 2). Text during a live course passes the gates of decision 3 in a
fixed order: a pending request, the command table, state-first session
routing, the re-plan approval gate, the verify intent gate, and only then
the session engine. The gates are deterministic; the two classifiers they
lead to run in their owners' steps and hand back what they do not claim.

**Phase 5 puts a voice stage in front of the router** (ADR 0021). A voice
message is transcribed before routing and either answered by the stage or
routed as a copy whose text is the transcript and whose payload is marked
``spoken``. The re-plan approval gate never takes a spoken event, so a misheard
word cannot approve a re-plan.
"""

from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import Any

from wiser.clock import Clock
from wiser.logging import get_logger
from wiser.models import (
    ContinuationOwner,
    EventKind,
    EventRecord,
    EventSource,
    LearningStep,
    MessageReason,
    OutboundMessage,
    RunOutcome,
    TimerRequest,
)
from wiser.owner_support import verify_gate
from wiser.planner.service import PLANNER_TIMER_KIND, Planner
from wiser.schedule_names import SETTINGS_OWNER, SETTINGS_TIMER_KIND
from wiser.session.service import SessionEngine
from wiser.session.state import SESSION_TIMER_KIND, is_confirmation, is_ready
from wiser.speech.stage import VoiceRun

log = get_logger(__name__)

MAX_ECHO_LENGTH = 500
TIMER_COMMAND = re.compile(r"^/timer(?:\s+(\d+))?\s*$", re.IGNORECASE)
DEFAULT_TIMER_SECONDS = 60
CHECKIN_TIMER_KIND = "checkin"
# Timer kinds that exist only to exercise the scheduler produce no message.
SILENT_TIMER_KINDS = frozenset({"noop", "soak"})
# ADR 0017 decision 2. Every timer kind the router accepts is named; any other
# is a routing error, never handed to Phase 1.
PHASE_ONE_TIMER_KINDS = frozenset({CHECKIN_TIMER_KIND, *SILENT_TIMER_KINDS})
PHASE_FOUR_OWNERS = ("nudge", "replan", "verifier")

_PHASE_FOUR_COMMAND = re.compile(r"^/(verify|approve)(?:@\w+)?\b", re.IGNORECASE)


VOICE_NOTE = (
    "Voice message received and saved. Voice answers are not supported yet, "
    "so please send text for now."
)
UNSUPPORTED_NOTE = "That message type is not supported yet. Please send text."


class Handler:
    def __init__(
        self,
        planner: Planner | None = None,
        sessions: SessionEngine | None = None,
        *,
        nudges: Any | None = None,
        replans: Any | None = None,
        verifier: Any | None = None,
        voice: Any | None = None,
        settings_owner: Any | None = None,
    ) -> None:
        self._planner = planner
        self._sessions = sessions
        # ADR 0021. None keeps the Phase 1 reply to voice, which is what a
        # handler built for a CLI command, or with no planner, still gives.
        self._voice = voice
        # ADR 0022 decision 4. Settings changes and dashboard requests arrive
        # as internal events, and a pending timezone folds on a timer.
        self._settings_owner = settings_owner
        # ADR 0017 decision 1. Typed loosely on purpose: the worker names the
        # owners by role and never imports one Phase 4 package from another.
        self._owners: dict[str, Any] = {
            name: owner
            for name, owner in (("nudge", nudges), ("replan", replans), ("verifier", verifier))
            if owner is not None
        }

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
        octx = {
            name: owner.context(outcome, run_id=run_id, correlation_id=correlation_id)
            for name, owner in self._owners.items()
        }
        voice_run = self._voice.new_run() if self._voice is not None else VoiceRun()
        for event in events:
            # Events are handled in arrival order whichever way they route, so
            # a mixed batch answers the user's message in its place rather
            # than after the planning work. ADR 0007 decision 8 writes for the
            # mixed batch rather than against it.
            if self._sessions is not None and sctx is not None and octx:
                # Every owner sees the session engine's in-memory course and
                # session, not the committed rows, so an event later in this
                # batch reads what an earlier one changed (NP-AC-13).
                view = await self._sessions.view(sctx)
                for owner_ctx in octx.values():
                    owner_ctx.view = view
            if (
                self._voice is not None
                and event.kind is EventKind.VOICE
                and event.source is EventSource.TELEGRAM
            ):
                routed = await self._voice.prepare(
                    event,
                    outcome=outcome,
                    planner=self._planner,
                    pctx=ctx,
                    sessions=self._sessions,
                    sctx=sctx,
                    run=voice_run,
                    now=now,
                )
                if routed is None:
                    continue
                event = routed
            owner = await self._route(event, ctx, sctx, octx)
            if owner == "settings":
                await self._settings_owner.handle(
                    event, outcome=outcome, sessions=self._sessions, sctx=sctx, now=now
                )
                continue
            if owner == "planner" and await self._planner.handle(event, ctx, now=now):
                continue
            if owner in self._owners:
                handled = await self._owners[owner].handle(event, octx[owner], now=now)
                if self._sessions is not None and sctx is not None:
                    # The session engine sees what the owner changed, so a
                    # pause or a pending request holds for the rest of the
                    # batch (the reverse of the view handed to owners).
                    self._sessions.observe(sctx, octx[owner].course_state)
                if handled:
                    continue
                # A Phase 4 owner declined a message: it routes on to the
                # session engine (ADR 0017 decision 3).
                owner = "session"
            if owner == "session" and self._sessions is not None and sctx is not None:
                if await self._sessions.handle(event, sctx, now=now):
                    continue
            if owner == "absent":
                log.info(
                    "an event for a Phase 4 owner that is not configured was dropped",
                    extra={"event_id": event.id, "event_source": str(event.source)},
                )
                continue
            if owner == "unrouted":
                log.error(
                    "routing error: an event has no machine to own it",
                    extra={"event_id": event.id, "event_source": str(event.source)},
                )
                continue
            self._phase_one(event, outcome, now=now)
        await self._planner.finish(ctx, now=now)
        for name, owner in self._owners.items():
            await owner.finish(octx[name], now=now)
        if self._sessions is not None and sctx is not None:
            await self._sessions.finish(sctx, now=now)
        return outcome

    async def _route(self, event: EventRecord, ctx, sctx, octx) -> str:
        """ADR 0011 decision 1 and ADR 0017 decisions 2 and 3. Returns an
        owner's name, phase_one, absent (a Phase 4 owner not configured) or
        unrouted."""
        assert self._planner is not None  # noqa: S101  the caller checked
        if event.source is EventSource.INTERNAL:
            owner = event.payload.get("owner") or str(ContinuationOwner.PLANNER)
            if owner == str(ContinuationOwner.PLANNER):
                return "planner"
            if owner == str(ContinuationOwner.SESSION) and self._sessions is not None:
                return "session"
            if owner == SETTINGS_OWNER:
                return "settings" if self._settings_owner is not None else "unrouted"
            return self._phase_four(owner)
        if event.source is EventSource.TIMER:
            kind = str(event.payload.get("timer_kind"))
            if kind == PLANNER_TIMER_KIND:
                return "planner"
            if kind == SESSION_TIMER_KIND:
                return "session" if self._sessions is not None else "unrouted"
            if kind in PHASE_ONE_TIMER_KINDS:
                return "phase_one"
            if kind == SETTINGS_TIMER_KIND:
                return "settings" if self._settings_owner is not None else "unrouted"
            return self._phase_four(kind)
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
            return await self._route_live_text(event, text, sctx, octx)
        return "planner" if await self._planner.takes(event, ctx) else "phase_one"

    def _phase_four(self, name: str) -> str:
        if name in self._owners:
            return name
        return "absent" if name in PHASE_FOUR_OWNERS else "unrouted"

    async def _route_live_text(self, event: EventRecord, text: str, sctx, octx) -> str:
        """ADR 0017 decision 3, in its fixed order."""
        assert self._sessions is not None  # noqa: S101  the caller checked
        course, session = await self._sessions.view(sctx)
        if course is None:
            return "session"
        verifier = self._owners.get("verifier")
        replans = self._owners.get("replan")
        # 1. A pending request, matched only against its exact grammar.
        if verifier is not None and course.pending_request:
            if await verifier.claims_pending(event, octx["verifier"]):
                return "verifier"
        # An end-course request is a pending request too (ADR 0017 decision
        # 3), held in its own column: its confirmation belongs to the session
        # engine and never reaches a Phase 4 classifier.
        if course.end_requested_at is not None and is_confirmation(text):
            return "session"
        # 2. The command table.
        command = _PHASE_FOUR_COMMAND.match(text)
        if command is not None:
            name = "verifier" if command.group(1).lower() == "verify" else "replan"
            return name if name in self._owners else "session"
        if text.startswith("/"):
            return "session"
        # 3. State-first session routing, unchanged.
        step = session.step if session is not None else None
        if step in (LearningStep.QUESTION, LearningStep.GRADING):
            return "session"
        if step is LearningStep.CHECKIN and is_ready(text):
            return "session"
        # 4. The re-plan approval gate: never at a waiting check-in, and never
        # for a spoken message (ADR 0021 decision 5).
        if (
            replans is not None
            and step is not LearningStep.CHECKIN
            and not _spoken(event)
            and await replans.has_pending(octx["replan"])
        ):
            return "replan"
        # 5. The verify intent gate.
        if (
            verifier is not None
            and verify_gate(text)
            and await verifier.has_read_list(octx["verifier"])
        ):
            return "verifier"
        # 6. Otherwise the session engine, as in Phase 3.
        return "session"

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


def _spoken(event: EventRecord) -> bool:
    """ADR 0021 decision 5: a transcribed voice message carries this marker."""
    payload = getattr(event, "payload", None) or {}
    return bool(payload.get("spoken"))
