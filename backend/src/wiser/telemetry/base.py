"""The telemetry interface and the event taxonomy.

ADR 0004 binds four constraints on this layer, and they are constraints
rather than advice:

1. Postgres remains the system of record. Everything emitted here is also
   reconstructable by SQL against events, timers, outbox and runs.
2. Emission is fire and forget. ``emit`` is synchronous and never awaits a
   network call, so a PostHog outage cannot slow a run down, let alone fail
   one.
3. Emission goes through this adapter. No vendor type appears outside it.
4. No message content and no raw Telegram user ID is ever emitted.

The taxonomy below is the tracking plan's table, transcribed. The plan's prose
says seventeen events and its table lists eighteen; the table is taken as
authoritative and the discrepancy is recorded as deviation 4 in
docs/features/event-backbone_doc.md.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Protocol


class Event(StrEnum):
    EVENT_RECEIVED = "event_received"
    EVENT_REJECTED = "event_rejected"
    RUN_STARTED = "run_started"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"
    MESSAGE_QUEUED = "message_queued"
    MESSAGE_SENT = "message_sent"
    MESSAGE_FAILED = "message_failed"
    TIMER_SCHEDULED = "timer_scheduled"
    TIMER_FIRED = "timer_fired"
    QUIET_HOURS_HELD = "quiet_hours_held"
    QUIET_HOURS_VIOLATED = "quiet_hours_violated"
    DUPLICATE_DELIVERY_DETECTED = "duplicate_delivery_detected"
    AMBIGUOUS_SEND_RESENT = "ambiguous_send_resent"
    WEBHOOK_DRAIN_RUN = "webhook_drain_run"
    WEBHOOK_HEALTH_CHANGED = "webhook_health_changed"
    ALERT_RAISED = "alert_raised"
    DEAD_LETTER_CREATED = "dead_letter_created"


# Constraint 4. Anything matching these names is stripped before emission,
# as a backstop against a careless call site.
FORBIDDEN_PROPERTIES = frozenset(
    {
        "text",
        "body",
        "message",
        "content",
        "sender_id",
        "chat_id",
        "telegram_user_id",
        "target",
        "email",
    }
)


def scrub(properties: dict[str, Any] | None) -> dict[str, Any]:
    if not properties:
        return {}
    return {k: v for k, v in properties.items() if k not in FORBIDDEN_PROPERTIES}


class Telemetry(Protocol):
    def emit(self, event: Event, properties: dict[str, Any] | None = None) -> None:
        """Record an event. Must never block and must never raise."""
        ...

    async def start(self) -> None: ...

    async def close(self) -> None: ...


class NullTelemetry:
    """Used when no PostHog key is configured. Emission becomes a no-op."""

    def emit(self, event: Event, properties: dict[str, Any] | None = None) -> None:
        return None

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None


class MemoryTelemetry:
    """Records events in memory so tests can assert on them."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def emit(self, event: Event, properties: dict[str, Any] | None = None) -> None:
        self.events.append((str(event), scrub(properties)))

    def count(self, event: Event) -> int:
        return sum(1 for name, _ in self.events if name == str(event))

    def properties_for(self, event: Event) -> list[dict[str, Any]]:
        return [props for name, props in self.events if name == str(event)]

    def clear(self) -> None:
        self.events.clear()

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None
