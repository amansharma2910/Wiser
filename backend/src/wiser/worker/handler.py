"""The placeholder handler.

Phase 1 has no model calls and no learning content, so this stands in for the
agent that arrives in Phase 2. It is deliberately pure: it takes the claimed
events and returns what the run should produce. No I/O, so the worker's
transaction boundaries stay obvious and the handler is trivially testable.

Reply policy, decided during implementation and worth stating because the
manual suite describes it two different ways: **one reply per inbound
message**. Manual test 10 step 9 requires exactly five replies for five
drained messages, which a per-batch reply cannot produce. Manual test 6's
expected result says "one reply covering the batch", but its stated failure
condition is a duplicate reply, which per-message replies do not produce.
Batching remains one run per burst, which is what M5 and AC-6 actually
require.
"""

from __future__ import annotations

import re
from datetime import timedelta

from wiser.clock import Clock
from wiser.models import (
    EventKind,
    EventRecord,
    EventSource,
    MessageReason,
    OutboundMessage,
    RunOutcome,
    TimerRequest,
)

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


def handle(events: list[EventRecord], *, clock: Clock) -> RunOutcome:
    outcome = RunOutcome()
    now = clock.now()

    for event in events:
        if event.source is EventSource.TIMER:
            _handle_timer(event, outcome)
            continue
        _handle_message(event, outcome, now=now)

    return outcome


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
