"""CP-AC-16. The Phase 1 handler behaviours, pinned.

Course planner QA section 12.3 unit test 1. ADR 0007 turns the handler seam
async and puts network I/O behind it, and the handler had no unit coverage at
all before this file: every assertion about it was integration coverage that
skipped without a database.

The rule for this file, from QA section 12.2: it is a characterisation test,
so it asserts what the handler does today, not what it ought to do. It was
written against the synchronous Phase 1 handler and must keep passing, with
identical expected values, after the conversion. If an assertion here has to
change to accommodate the new seam, the seam changed behaviour and that is a
defect rather than a test to update.

The five behaviours, named in the QA section: echo, the timer command, the
voice note reply, the unsupported type reply, and one reply per inbound
message.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from wiser.clock import ManualClock
from wiser.models import (
    EventKind,
    EventRecord,
    EventSource,
    EventStatus,
    MessageReason,
)
from wiser.worker.handler import (
    DEFAULT_TIMER_SECONDS,
    MAX_ECHO_LENGTH,
    UNSUPPORTED_NOTE,
    VOICE_NOTE,
    Handler,
)

T0 = datetime(2026, 11, 18, 12, 0, 0, tzinfo=UTC)
CHAT = 424242


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(T0)


@pytest.fixture
def handler() -> Handler:
    """The handler with no planner, which is the Phase 1 configuration."""
    return Handler()


def message_event(
    event_id: int,
    *,
    text: str | None = "hello",
    kind: EventKind = EventKind.TEXT,
    chat_id: int | None = CHAT,
    voice_file_id: str | None = None,
) -> EventRecord:
    return EventRecord(
        id=event_id,
        source=EventSource.TELEGRAM,
        kind=kind,
        update_id=event_id,
        timer_id=None,
        chat_id=chat_id,
        sender_id=CHAT,
        text=text,
        voice_file_id=voice_file_id,
        payload={},
        status=EventStatus.CLAIMED,
        attempts=1,
        correlation_id=f"corr-{event_id}",
        created_at=T0,
    )


def timer_event(event_id: int, *, kind: str, target: str | None = str(CHAT)) -> EventRecord:
    payload: dict = {"timer_kind": kind, "payload": {}}
    if target is not None:
        payload["payload"] = {"target": target}
    return EventRecord(
        id=event_id,
        source=EventSource.TIMER,
        kind=EventKind.TIMER,
        update_id=None,
        timer_id=event_id,
        chat_id=None,
        sender_id=None,
        text=None,
        voice_file_id=None,
        payload=payload,
        status=EventStatus.CLAIMED,
        attempts=1,
        correlation_id=f"corr-{event_id}",
        created_at=T0,
    )


class TestEcho:
    async def test_a_text_message_is_echoed_back_to_its_chat(self, handler, clock):
        outcome = await handler.handle([message_event(1, text="hello")], clock=clock)

        assert len(outcome.messages) == 1
        message = outcome.messages[0]
        assert message.target == str(CHAT)
        assert message.body == "Wiser received: hello"
        assert message.reason is MessageReason.REPLY
        assert outcome.timers == []

    async def test_a_long_message_is_truncated_at_the_echo_length(self, handler, clock):
        body = "x" * (MAX_ECHO_LENGTH + 50)

        outcome = await handler.handle([message_event(2, text=body)], clock=clock)

        echoed = outcome.messages[0].body
        assert echoed == f"Wiser received: {'x' * MAX_ECHO_LENGTH}..."

    async def test_a_message_with_no_chat_produces_nothing(self, handler, clock):
        outcome = await handler.handle([message_event(3, chat_id=None)], clock=clock)

        assert outcome.messages == []


class TestTimerCommand:
    async def test_the_bare_command_uses_the_default_delay(self, handler, clock):
        outcome = await handler.handle([message_event(4, text="/timer")], clock=clock)

        assert len(outcome.timers) == 1
        timer = outcome.timers[0]
        assert timer.kind == "checkin"
        assert timer.due_at == T0 + timedelta(seconds=DEFAULT_TIMER_SECONDS)
        assert timer.payload == {"target": str(CHAT)}
        assert (
            outcome.messages[0].body == f"Timer set for {DEFAULT_TIMER_SECONDS} seconds from now."
        )

    async def test_an_explicit_delay_is_honoured(self, handler, clock):
        outcome = await handler.handle([message_event(5, text="/timer 30")], clock=clock)

        assert (outcome.timers[0].due_at - T0).total_seconds() == 30
        assert outcome.messages[0].body == "Timer set for 30 seconds from now."

    async def test_a_fired_timer_announces_its_kind(self, handler, clock):
        outcome = await handler.handle([timer_event(6, kind="checkin")], clock=clock)

        assert outcome.messages[0].body == "Timer fired: checkin."
        assert outcome.messages[0].target == str(CHAT)

    @pytest.mark.parametrize("kind", ["noop", "soak"])
    async def test_a_silent_timer_kind_produces_no_message(self, handler, clock, kind):
        outcome = await handler.handle([timer_event(7, kind=kind)], clock=clock)

        assert outcome.messages == []

    async def test_a_timer_with_no_target_produces_no_message(self, handler, clock):
        outcome = await handler.handle([timer_event(8, kind="checkin", target=None)], clock=clock)

        assert outcome.messages == []


class TestNonTextKinds:
    async def test_a_voice_note_is_answered_rather_than_dropped(self, handler, clock):
        event = message_event(9, text=None, kind=EventKind.VOICE, voice_file_id="voice-abc")

        outcome = await handler.handle([event], clock=clock)

        assert outcome.messages[0].body == VOICE_NOTE

    async def test_an_unsupported_kind_says_so(self, handler, clock):
        event = message_event(10, text=None, kind=EventKind.UNSUPPORTED)

        outcome = await handler.handle([event], clock=clock)

        assert outcome.messages[0].body == UNSUPPORTED_NOTE


class TestOneReplyPerInboundMessage:
    """Manual test 10 step 9 requires five replies for five drained messages.

    A per-batch reply cannot produce that, which is why the handler docstring
    records the policy explicitly.
    """

    async def test_five_messages_in_one_batch_produce_five_replies(self, handler, clock):
        events = [message_event(index, text=f"message {index}") for index in range(1, 6)]

        outcome = await handler.handle(events, clock=clock)

        assert len(outcome.messages) == 5
        assert [m.body for m in outcome.messages] == [
            f"Wiser received: message {index}" for index in range(1, 6)
        ]

    async def test_a_mixed_batch_answers_each_member(self, handler, clock):
        events = [
            message_event(20, text="hello"),
            timer_event(21, kind="checkin"),
            message_event(22, text="/timer 15"),
        ]

        outcome = await handler.handle(events, clock=clock)

        assert [m.body for m in outcome.messages] == [
            "Wiser received: hello",
            "Timer fired: checkin.",
            "Timer set for 15 seconds from now.",
        ]
        assert len(outcome.timers) == 1
