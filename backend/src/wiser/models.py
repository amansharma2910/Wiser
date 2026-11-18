"""Internal domain types.

M13 requires that no channel-specific type crosses the adapter boundary.
Everything below is channel neutral: a Telegram update becomes a
``NormalisedUpdate`` inside the adapter, and the worker, sender and scheduler
never see anything else.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class EventSource(StrEnum):
    TELEGRAM = "telegram"
    TIMER = "timer"


class EventKind(StrEnum):
    TEXT = "text"
    VOICE = "voice"
    UNSUPPORTED = "unsupported"
    TIMER = "timer"


class EventStatus(StrEnum):
    PENDING = "pending"
    CLAIMED = "claimed"
    DONE = "done"
    DEAD = "dead"


class TimerStatus(StrEnum):
    PENDING = "pending"
    FIRED = "fired"
    CANCELLED = "cancelled"


class OutboxStatus(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    DEAD = "dead"


class RunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class RejectionReason(StrEnum):
    NOT_ALLOWLISTED = "not_allowlisted"
    MALFORMED = "malformed"
    UNSUPPORTED = "unsupported"


class IngestOutcome(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    REJECTED = "rejected"


class MessageReason(StrEnum):
    REPLY = "reply"
    NUDGE = "nudge"
    ALERT = "alert"


class Transport(StrEnum):
    POLLING = "polling"
    WEBHOOK = "webhook"


@dataclass(frozen=True)
class NormalisedUpdate:
    """One inbound update, stripped of everything channel specific.

    ``raw`` is stored verbatim in the event row. It is identical for both
    transports because Telegram sends the same Update object either way, which
    is what makes AC-24 provable rather than merely likely.
    """

    update_id: int
    chat_id: int | None
    sender_id: int | None
    kind: EventKind
    text: str | None = None
    voice_file_id: str | None = None
    sent_at: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OutboundMessage:
    """A message to send. The target is an opaque channel address."""

    target: str
    body: str
    reason: MessageReason = MessageReason.REPLY
    idempotency_key: str | None = None


@dataclass(frozen=True)
class SendResult:
    """What the channel returned. ``provider_message_id`` is opaque."""

    provider_message_id: str


@dataclass(frozen=True)
class ChannelIdentity:
    """Who the agent is on its channel. On Telegram this is getMe."""

    id: str
    username: str | None = None
    display_name: str | None = None


@dataclass(frozen=True)
class TransportHealth:
    """M14. Channel neutral view of inbound transport health.

    On Telegram this is getWebhookInfo. The scheduler never sees that name,
    which is what keeps the webhook health poll inside the M13 boundary.
    """

    healthy: bool
    url_configured: bool
    pending_count: int = 0
    last_error_at: datetime | None = None
    last_error_message: str | None = None


@dataclass(frozen=True)
class IngestResult:
    outcome: IngestOutcome
    update_id: int | None = None
    event_id: int | None = None
    reason: RejectionReason | None = None
    correlation_id: str | None = None

    @property
    def accepted(self) -> bool:
        return self.outcome is IngestOutcome.ACCEPTED


@dataclass
class EventRecord:
    id: int
    source: EventSource
    kind: EventKind
    update_id: int | None
    timer_id: int | None
    chat_id: int | None
    sender_id: int | None
    text: str | None
    voice_file_id: str | None
    payload: dict[str, Any]
    status: EventStatus
    attempts: int
    correlation_id: str | None
    created_at: datetime
    # Set when this event was reclaimed from a run that died holding it.
    previous_run: uuid.UUID | None = None


@dataclass
class TimerRequest:
    """A follow-up timer a run asks for. Kinds are open ended, per M6."""

    kind: str
    due_at: datetime
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class RunOutcome:
    """What a worker run produced. Committed as one transaction, per M8."""

    messages: list[OutboundMessage] = field(default_factory=list)
    timers: list[TimerRequest] = field(default_factory=list)


@dataclass
class RunRecord:
    id: uuid.UUID
    trigger: str
    batch_size: int
    status: RunStatus
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: int | None = None
    events_processed: int = 0
    messages_queued: int = 0
    timers_set: int = 0
    error_class: str | None = None
    correlation_id: str | None = None
