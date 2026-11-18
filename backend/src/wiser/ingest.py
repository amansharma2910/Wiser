"""The shared ingest path.

M1 is explicit that the transport layer is a thin shim and that
deduplication, persistence, batching and processing are one code path. This
module is that path. Both the webhook receiver and the polling loop call it
with an already normalised update, which is what makes M19 and AC-24 hold by
construction rather than by vigilance.

Acknowledgement rules, from AC-3:

* Webhook mode returns 2XX only after the insert has committed.
* Polling mode advances the stored offset in the same transaction as the
  insert, so the Telegram cursor is never moved past an update that was not
  stored.

Neither path acknowledges an update it has not persisted.
"""

from __future__ import annotations

from datetime import datetime

import asyncpg

from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.logging import get_logger, new_correlation_id
from wiser.models import (
    EventKind,
    IngestOutcome,
    IngestResult,
    NormalisedUpdate,
    RejectionReason,
    Transport,
)
from wiser.repository import insert_telegram_event
from wiser.state_keys import POLLING_OFFSET
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

# Re-exported so transports import one name, not two.
POLLING_OFFSET_KEY = POLLING_OFFSET

_REJECTION_PHRASES = {
    RejectionReason.NOT_ALLOWLISTED: "sender is not allowlisted",
    RejectionReason.MALFORMED: "payload is malformed",
    RejectionReason.UNSUPPORTED: "update type is not supported",
}


class Ingestor:
    def __init__(
        self,
        db: Database,
        *,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._telemetry = telemetry

    # ------------------------------------------------------------ decisions

    def classify(self, update: NormalisedUpdate) -> RejectionReason | None:
        """Everything that is decided before a row is written."""
        if update.sender_id is None or update.chat_id is None:
            return RejectionReason.MALFORMED
        # M2. The allowlist is a numeric Telegram user ID, which is stable and
        # strictly tighter than the phone number match it replaced.
        if not self._settings.is_allowlisted(update.sender_id):
            return RejectionReason.NOT_ALLOWLISTED
        return None

    # ------------------------------------------------------------- persist

    async def ingest(
        self,
        conn: asyncpg.Connection,
        update: NormalisedUpdate,
        *,
        received_at: datetime | None = None,
    ) -> IngestResult:
        """Persist one update inside the caller's transaction.

        Telemetry is deliberately not emitted here. The caller emits it after
        the commit, by calling ``report``, because the tracking plan puts
        event_received after the commit and before the acknowledgement.
        """
        now = received_at or self._clock.now()
        reason = self.classify(update)
        if reason is not None:
            return IngestResult(
                outcome=IngestOutcome.REJECTED, update_id=update.update_id, reason=reason
            )

        correlation_id = new_correlation_id()
        event_id = await insert_telegram_event(conn, update, correlation_id=correlation_id, now=now)
        if event_id is None:
            # M3. The same update_id has already been stored. Either transport
            # may deliver it any number of times; this is the absorber.
            return IngestResult(outcome=IngestOutcome.DUPLICATE, update_id=update.update_id)
        return IngestResult(
            outcome=IngestOutcome.ACCEPTED,
            update_id=update.update_id,
            event_id=event_id,
            correlation_id=correlation_id,
        )

    def report(
        self,
        result: IngestResult,
        update: NormalisedUpdate,
        *,
        transport: Transport,
        received_at: datetime | None = None,
    ) -> None:
        """Log and emit. Called after the commit, before the acknowledgement."""
        now = received_at or self._clock.now()
        latency_ms = None
        if update.sent_at is not None:
            latency_ms = int((now - update.sent_at).total_seconds() * 1000)

        if result.outcome is IngestOutcome.REJECTED:
            # AC-5 requires a reason in the log. A silent drop is a failure,
            # because it is indistinguishable from a bug.
            reason = result.reason or RejectionReason.MALFORMED
            # The message text matters: manual test 3 greps for the phrase, and
            # the structured reason is for machines.
            log.warning(
                f"update rejected: {_REJECTION_PHRASES[reason]}",
                extra={
                    "reason": str(result.reason),
                    "update_id": update.update_id,
                    "transport": str(transport),
                },
            )
            self._telemetry.emit(Event.EVENT_REJECTED, {"reason": str(result.reason)})
            return

        log.info(
            "update ingested",
            extra={
                "update_id": update.update_id,
                "event_id": result.event_id,
                "kind": str(update.kind),
                "transport": str(transport),
                "dedup_hit": result.outcome is IngestOutcome.DUPLICATE,
                "correlation_id": result.correlation_id,
            },
        )
        self._telemetry.emit(
            Event.EVENT_RECEIVED,
            {
                "source": "telegram",
                "kind": str(update.kind),
                "transport": str(transport),
                "dedup_hit": result.outcome is IngestOutcome.DUPLICATE,
                "latency_ms": latency_ms,
            },
        )

    async def ingest_committed(
        self, update: NormalisedUpdate, *, transport: Transport
    ) -> IngestResult:
        """Persist in its own transaction, then report. The webhook path."""
        received_at = self._clock.now()
        reason = self.classify(update)
        if reason is not None:
            result = IngestResult(
                outcome=IngestOutcome.REJECTED, update_id=update.update_id, reason=reason
            )
            self.report(result, update, transport=transport, received_at=received_at)
            return result

        async with self._db.transaction() as conn:
            result = await self.ingest(conn, update, received_at=received_at)
        self.report(result, update, transport=transport, received_at=received_at)
        return result


def acknowledgement_note(update: NormalisedUpdate) -> str | None:
    """What the user is told when we store something we cannot act on yet.

    S1 keeps a voice message's file_id. The edge case list requires the user
    be told it is not supported yet rather than hearing nothing, because
    silence is indistinguishable from a failure.
    """
    if update.kind is EventKind.VOICE:
        return (
            "Voice message received and saved. Voice answers are not supported yet, "
            "so please send text for now."
        )
    if update.kind is EventKind.UNSUPPORTED:
        return "That message type is not supported yet. Please send text."
    return None
