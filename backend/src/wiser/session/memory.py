"""Learner memory: recall, sync and forget (ADR 0013).

Postgres holds every fact; mem0 is a recall index over it. Recall asks mem0
first, bounded by ADR 0006 parameters 33 and 34, and falls back to a
topic-keyed query on the record on any failure, so mem0 being down, slow or
out of quota degrades recall from semantic to topic-keyed and never blocks a
session (ML-AC-6). Writes to mem0 are drained from the record by a timer, not
made in the step that created the fact (decision 3), so no fact is lost to an
outage (ML-AC-7).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta

from wiser.backoff import backoff_delay
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.faults import FaultPoint, crash_if_armed
from wiser.logging import get_logger
from wiser.memory.base import MemoryAdapter, MemoryError
from wiser.models import DomainOp, DomainWrite, LearnerFact
from wiser.repository import (
    facts_by_ids,
    facts_due_for_delete,
    facts_due_for_sync,
    facts_for_topic,
)
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)


@dataclass(frozen=True)
class Recall:
    facts: list[LearnerFact]
    source: str  # "mem0" or "postgres"


class LearnerMemory:
    def __init__(
        self,
        *,
        db: Database,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
        adapter: MemoryAdapter | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._telemetry = telemetry
        self._adapter = adapter

    async def recall(
        self, *, course_id: int, topic_position: int, query: str, purpose: str
    ) -> Recall:
        """Facts for a lesson, a question-writing call or feedback (M8)."""
        limit = self._settings.memory_recall_limit
        started = self._clock.now()
        recall: Recall | None = None
        if self._adapter is not None:
            try:
                hits = await asyncio.wait_for(
                    self._adapter.search(query=query, limit=limit, course_id=course_id),
                    timeout=self._settings.memory_recall_timeout_seconds,
                )
                ids = [hit.fact_id for hit in hits if hit.fact_id is not None]
                async with self._db.acquire() as conn:
                    found = await facts_by_ids(conn, ids)
                by_id = {fact.id: fact for fact in found}
                # Misconceptions from another course are not recalled
                # (memory-layer S3); preferences carry across.
                ordered = [
                    by_id[i]
                    for i in ids
                    if i in by_id
                    and (by_id[i].course_id == course_id or by_id[i].kind.value == "preference")
                ]
                recall = Recall(ordered[:limit], "mem0")
            except (TimeoutError, MemoryError) as exc:
                self._unavailable("search", exc)
        if recall is None:
            async with self._db.acquire() as conn:
                facts = await facts_for_topic(
                    conn, course_id=course_id, topic_position=topic_position, limit=limit
                )
            recall = Recall(facts, "postgres")
        self._telemetry.emit(
            Event.FACTS_RECALLED,
            {
                "course_id": course_id,
                "purpose": purpose,
                "count": len(recall.facts),
                "source": recall.source,
                "latency_ms": int((self._clock.now() - started).total_seconds() * 1000),
                "cross_course": sum(1 for fact in recall.facts if fact.course_id != course_id),
            },
        )
        return recall

    async def sync_due(self, *, now: datetime) -> tuple[list[DomainWrite], bool]:
        """Drain the record into mem0. Returns the writes that mark each fact
        synced or schedule its retry, applied in the run transaction, and
        whether the drain should run again (a failure, or a full batch).

        A fact added to mem0 whose synced mark does not commit is added again
        on retry. That window is ``crash_after_memory_sync``, and mem0 holds
        the fact id in metadata so recall de-duplicates by it (ML-AC-1's
        memory counterpart).
        """
        if self._adapter is None:
            return [], False
        writes: list[DomainWrite] = []
        again = False
        async with self._db.acquire() as conn:
            due = await facts_due_for_sync(conn, now=now, limit=self._settings.memory_sync_batch)
            deletes = await facts_due_for_delete(conn, limit=self._settings.memory_sync_batch)
        for fact in due:
            try:
                memory_id = await asyncio.wait_for(
                    self._adapter.add(
                        fact_id=fact.id,
                        text=fact.fact,
                        kind=fact.kind.value,
                        course_id=fact.course_id,
                        topic_position=fact.topic_position,
                    ),
                    timeout=self._settings.memory_recall_timeout_seconds * 2,
                )
            except (TimeoutError, MemoryError) as exc:
                again = True
                self._unavailable("add", exc)
                delay = backoff_delay(
                    fact.sync_attempts + 1, self._settings.memory_sync_retry_schedule, jitter=False
                )
                writes.append(
                    DomainWrite(
                        op=DomainOp.MARK_FACT_SYNC_FAILED,
                        payload={
                            "fact_id": fact.id,
                            "next_sync_at": (now + timedelta(seconds=delay)).isoformat(),
                        },
                    )
                )
                continue
            crash_if_armed(self._settings.fault_injection, FaultPoint.CRASH_AFTER_MEMORY_SYNC)
            writes.append(
                DomainWrite(
                    op=DomainOp.MARK_FACT_SYNCED,
                    payload={"fact_id": fact.id, "mem0_id": memory_id},
                )
            )
            lag = int((now - fact.created_at).total_seconds()) if fact.created_at else 0
            self._telemetry.emit(Event.FACT_SYNCED, {"kind": fact.kind.value, "lag_s": lag})
        for fact in deletes:
            try:
                await asyncio.wait_for(
                    self._adapter.delete(memory_id=str(fact.mem0_id)),
                    timeout=self._settings.memory_recall_timeout_seconds * 2,
                )
            except (TimeoutError, MemoryError) as exc:
                # ML-AC-11. Retried on the next drain, like a failed write.
                again = True
                self._unavailable("delete", exc)
                continue
            writes.append(DomainWrite(op=DomainOp.MARK_FACT_DELETED, payload={"fact_id": fact.id}))
        batch = self._settings.memory_sync_batch
        return writes, again or len(due) >= batch or len(deletes) >= batch

    def _unavailable(self, operation: str, exc: BaseException) -> None:
        error_class = type(exc).__name__
        log.warning("mem0 unavailable", extra={"operation": operation, "error_class": error_class})
        self._telemetry.emit(
            Event.MEMORY_UNAVAILABLE, {"operation": operation, "error_class": error_class}
        )
