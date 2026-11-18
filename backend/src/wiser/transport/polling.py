"""Long polling transport (getUpdates).

The development transport, and the recovery transport for a failed webhook.

The offset is the acknowledgement. Telegram treats a getUpdates call carrying
``offset = n`` as confirmation of everything below n, so the stored offset is
advanced in the same transaction as the insert and never before it. That is
AC-3 for this transport: nothing is acknowledged that was not stored.

A rejected update still advances the offset. It has to: an update from a
non-allowlisted sender is never written to events (AC-5), so if the offset did
not move past it, Telegram would redeliver it forever.
"""

from __future__ import annotations

import asyncio

from wiser.channels.base import ChannelAdapter, ChannelConflictError, ChannelError
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.ingest import POLLING_OFFSET_KEY, Ingestor
from wiser.logging import get_logger
from wiser.models import IngestOutcome, IngestResult, Transport
from wiser.repository import get_state, set_state

log = get_logger(__name__)


class PollingTransport:
    def __init__(
        self,
        adapter: ChannelAdapter,
        *,
        db: Database,
        ingestor: Ingestor,
        settings: Settings,
        clock: Clock,
    ) -> None:
        self._adapter = adapter
        self._db = db
        self._ingestor = ingestor
        self._settings = settings
        self._clock = clock
        self._stopping = asyncio.Event()

    async def offset(self) -> int | None:
        async with self._db.acquire() as conn:
            value = await get_state(conn, POLLING_OFFSET_KEY)
        return int(value) if value is not None else None

    async def poll_once(self, *, timeout: int | None = None) -> list[IngestResult]:
        """One getUpdates cycle. Returns a result per update received."""
        offset = await self.offset()
        updates = await self._adapter.fetch_updates(
            offset=offset,
            timeout=timeout if timeout is not None else self._settings.polling_timeout_seconds,
        )
        results: list[IngestResult] = []
        for update in sorted(updates, key=lambda u: u.update_id):
            received_at = self._clock.now()
            reason = self._ingestor.classify(update)
            async with self._db.transaction() as conn:
                if reason is None:
                    result = await self._ingestor.ingest(conn, update, received_at=received_at)
                else:
                    result = IngestResult(
                        outcome=IngestOutcome.REJECTED,
                        update_id=update.update_id,
                        reason=reason,
                    )
                # Same transaction as the insert. The cursor cannot outrun the
                # data, and it cannot stall on an update we deliberately drop.
                await set_state(conn, POLLING_OFFSET_KEY, update.update_id + 1, now=received_at)
            self._ingestor.report(
                result, update, transport=Transport.POLLING, received_at=received_at
            )
            results.append(result)
        return results

    async def run_forever(self) -> None:
        log.info("polling transport started")
        while not self._stopping.is_set():
            try:
                await self.poll_once()
            except ChannelConflictError:
                # A webhook is registered. Running both is the one thing the
                # edge case list forbids outright, so stop rather than fight.
                log.error(
                    "getUpdates conflicts with a registered webhook. "
                    "Delete the webhook before polling."
                )
                await asyncio.sleep(30)
            except ChannelError as exc:
                log.warning("polling cycle failed", extra={"error_class": type(exc).__name__})
                await asyncio.sleep(5)
            except Exception as exc:
                log.exception(
                    "unexpected polling failure", extra={"error_class": type(exc).__name__}
                )
                await asyncio.sleep(5)

    def stop(self) -> None:
        self._stopping.set()
