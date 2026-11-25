"""The search call ledger (search-fallback S2).

One row per provider call, so the health view can count searches served by
each provider and failed over the last 24 hours without PostHog. Like the
model gateway's spend ledger it commits in its own transaction, and unlike it
a failed write is logged and dropped: the counter is an operator's view, and
research must never fail because it could not be counted. The query is never
written.
"""

from __future__ import annotations

from datetime import datetime

from wiser.db import Database
from wiser.logging import get_logger
from wiser.repository import record_search_call

log = get_logger(__name__)


class SearchLedger:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def record(
        self,
        *,
        provider: str,
        fallback: bool,
        outcome: str,
        hits: int,
        latency_ms: int,
        now: datetime,
    ) -> None:
        try:
            async with self._db.transaction() as conn:
                await record_search_call(
                    conn,
                    provider=provider,
                    fallback=fallback,
                    outcome=outcome,
                    hits=hits,
                    latency_ms=latency_ms,
                    now=now,
                )
        except Exception as exc:  # noqa: BLE001  the counter never fails research
            log.warning("could not record a search call", extra={"error_class": type(exc).__name__})
