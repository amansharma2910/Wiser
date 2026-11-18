"""Every SQL statement in the system.

Keeping the statements in one place is what makes the four modules
independent in practice: they share a schema, not code paths. The repository
takes a connection rather than opening one, so callers control transaction
boundaries. M8 depends on that: the outbox write, the timer write and the
event completion must commit together.

Every statement takes the current instant as a parameter instead of calling
``now()``, per the rule in wiser.clock.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

import asyncpg

from wiser.models import (
    EventKind,
    EventRecord,
    EventSource,
    EventStatus,
    MessageReason,
    NormalisedUpdate,
    OutboxStatus,
    RunStatus,
    TimerStatus,
)

_EVENT_COLUMN_NAMES = (
    "id",
    "source",
    "kind",
    "update_id",
    "timer_id",
    "chat_id",
    "sender_id",
    "text",
    "voice_file_id",
    "payload",
    "status",
    "attempts",
    "claimed_by",
    "lease_expires_at",
    "correlation_id",
    "created_at",
    "processed_at",
)
_EVENT_COLUMNS = ", ".join(_EVENT_COLUMN_NAMES)
# The claim statement joins a CTE that also has an id column, so the returning
# list has to be qualified or Postgres cannot tell which id is meant.
_EVENT_COLUMNS_QUALIFIED = ", ".join(f"e.{name}" for name in _EVENT_COLUMN_NAMES)


def _as_event(row: asyncpg.Record) -> EventRecord:
    return EventRecord(
        id=row["id"],
        source=EventSource(row["source"]),
        kind=EventKind(row["kind"]),
        update_id=row["update_id"],
        timer_id=row["timer_id"],
        chat_id=row["chat_id"],
        sender_id=row["sender_id"],
        text=row["text"],
        voice_file_id=row["voice_file_id"],
        payload=row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"]),
        status=EventStatus(row["status"]),
        attempts=row["attempts"],
        correlation_id=row["correlation_id"],
        created_at=row["created_at"],
        previous_run=row["previous_run"] if "previous_run" in row.keys() else None,
    )


# ---------------------------------------------------------------- inbox


async def insert_telegram_event(
    conn: asyncpg.Connection,
    update: NormalisedUpdate,
    *,
    correlation_id: str,
    now: datetime,
) -> int | None:
    """M3. Insert an inbound update, or return None when it is a duplicate.

    The unique index on update_id is what makes redelivery by either
    transport a no-op. Note that the transport is deliberately absent from
    this row: M19 and AC-24 require the two transports to store identical
    rows, so the transport is recorded in telemetry and logs only.
    """
    return await conn.fetchval(
        """
        insert into events (
            source, kind, update_id, chat_id, sender_id, text, voice_file_id, payload,
            status, attempts, correlation_id, created_at
        )
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, 0, $10, $11)
        on conflict (update_id) where update_id is not null do nothing
        returning id
        """,
        EventSource.TELEGRAM.value,
        update.kind.value,
        update.update_id,
        update.chat_id,
        update.sender_id,
        update.text,
        update.voice_file_id,
        update.raw,
        EventStatus.PENDING.value,
        correlation_id,
        now,
    )


async def insert_timer_event(
    conn: asyncpg.Connection,
    *,
    timer_id: int,
    kind: str,
    payload: dict[str, Any],
    due_at: datetime,
    correlation_id: str,
    now: datetime,
) -> int:
    """M7. A fired timer becomes an ordinary inbox event."""
    body = {"timer_kind": kind, "payload": payload, "due_at": due_at.isoformat()}
    return await conn.fetchval(
        """
        insert into events (
            source, kind, timer_id, payload, status, attempts, correlation_id, created_at
        )
        values ($1, $2, $3, $4, $5, 0, $6, $7)
        returning id
        """,
        EventSource.TIMER.value,
        EventKind.TIMER.value,
        timer_id,
        body,
        EventStatus.PENDING.value,
        correlation_id,
        now,
    )


async def event_by_update_id(conn: asyncpg.Connection, update_id: int) -> EventRecord | None:
    row = await conn.fetchrow(
        f"select {_EVENT_COLUMNS} from events where update_id = $1", update_id
    )
    return _as_event(row) if row else None


async def dead_letter_exhausted_events(
    conn: asyncpg.Connection, *, now: datetime, max_attempts: int
) -> list[EventRecord]:
    """C1. An event that has been claimed too many times stops being retried."""
    rows = await conn.fetch(
        f"""
        update events
        set status = $1, processed_at = $2
        where status = $3 and attempts >= $4
        returning {_EVENT_COLUMNS}
        """,
        EventStatus.DEAD.value,
        now,
        EventStatus.PENDING.value,
        max_attempts,
    )
    return [_as_event(row) for row in rows]


async def newest_pending_created_at(conn: asyncpg.Connection) -> datetime | None:
    return await conn.fetchval(
        "select max(created_at) from events where status = $1", EventStatus.PENDING.value
    )


async def count_reclaimable(conn: asyncpg.Connection, *, now: datetime) -> int:
    return await conn.fetchval(
        """
        select count(*) from events
        where status = $1 and lease_expires_at is not null and lease_expires_at <= $2
        """,
        EventStatus.CLAIMED.value,
        now,
    )


async def claim_batch(
    conn: asyncpg.Connection,
    *,
    run_id: uuid.UUID,
    now: datetime,
    lease_seconds: int,
) -> list[EventRecord]:
    """M5 and M16. Claim every claimable event as one batch.

    ``FOR UPDATE SKIP LOCKED`` keeps two workers from fighting over the same
    rows, and the lease is what makes a crashed run's work recoverable. The
    debounce decision is taken by the caller, because it is policy rather
    than storage.
    """
    rows = await conn.fetch(
        f"""
        with claimable as (
            select id, claimed_by as previous_run from events
            where status = $3
               or (status = $4 and lease_expires_at is not null and lease_expires_at <= $2)
            order by id
            for update skip locked
        )
        update events e
        set status = $4,
            claimed_by = $1,
            lease_expires_at = $2::timestamptz + make_interval(secs => $5),
            attempts = e.attempts + 1
        from claimable c
        where e.id = c.id
        returning {_EVENT_COLUMNS_QUALIFIED}, c.previous_run
        """,
        run_id,
        now,
        EventStatus.PENDING.value,
        EventStatus.CLAIMED.value,
        float(lease_seconds),
    )
    return [_as_event(row) for row in rows]


async def complete_events(conn: asyncpg.Connection, event_ids: list[int], *, now: datetime) -> None:
    await conn.execute(
        """
        update events
        set status = $1, processed_at = $2, claimed_by = null, lease_expires_at = null
        where id = any($3::bigint[])
        """,
        EventStatus.DONE.value,
        now,
        event_ids,
    )


async def release_events(conn: asyncpg.Connection, event_ids: list[int]) -> None:
    """Return claimed events to pending without waiting for the lease."""
    await conn.execute(
        """
        update events
        set status = $1, claimed_by = null, lease_expires_at = null
        where id = any($2::bigint[])
        """,
        EventStatus.PENDING.value,
        event_ids,
    )


# ---------------------------------------------------------------- timers


async def insert_timer(
    conn: asyncpg.Connection,
    *,
    kind: str,
    due_at: datetime,
    payload: dict[str, Any] | None = None,
    correlation_id: str | None = None,
    now: datetime,
) -> int:
    return await conn.fetchval(
        """
        insert into timers (kind, payload, due_at, status, correlation_id, created_at)
        values ($1, $2, $3, $4, $5, $6)
        returning id
        """,
        kind,
        payload or {},
        due_at,
        TimerStatus.PENDING.value,
        correlation_id,
        now,
    )


async def claim_due_timers(
    conn: asyncpg.Connection, *, now: datetime, limit: int = 500
) -> list[asyncpg.Record]:
    """M7. Claim and mark fired in one statement, inside the caller's transaction."""
    return await conn.fetch(
        """
        with due as (
            select id from timers
            where status = $2 and due_at <= $1
            order by due_at, id
            limit $3
            for update skip locked
        )
        update timers t
        set status = $4, fired_at = $1
        from due
        where t.id = due.id
        returning t.id, t.kind, t.payload, t.due_at, t.correlation_id
        """,
        now,
        TimerStatus.PENDING.value,
        limit,
        TimerStatus.FIRED.value,
    )


async def count_due_timers(conn: asyncpg.Connection, *, now: datetime) -> int:
    return await conn.fetchval(
        "select count(*) from timers where status = $1 and due_at <= $2",
        TimerStatus.PENDING.value,
        now,
    )


async def count_pending_timers(conn: asyncpg.Connection) -> int:
    return await conn.fetchval(
        "select count(*) from timers where status = $1", TimerStatus.PENDING.value
    )


# ---------------------------------------------------------------- outbox


async def next_held_slot(
    conn: asyncpg.Connection, *, window_end: datetime, release_rate_seconds: int
) -> datetime:
    """AC-17. The next free slot in the paced overnight release.

    Both the queue-time gate and the send-time re-check go through this, so a
    retry that happens to land inside the window joins the same queue instead
    of colliding with it.
    """
    latest = await conn.fetchval(
        """
        select max(send_after) from outbox
        where status = any($1::text[]) and send_after >= $2
        """,
        [OutboxStatus.QUEUED.value, OutboxStatus.SENDING.value],
        window_end,
    )
    if latest is None:
        return window_end
    return latest + timedelta(seconds=release_rate_seconds)


async def insert_outbox(
    conn: asyncpg.Connection,
    *,
    idempotency_key: str,
    target: str,
    body: str,
    reason: MessageReason,
    send_after: datetime,
    held_for_quiet_hours: bool,
    run_id: uuid.UUID | None,
    correlation_id: str | None,
    now: datetime,
) -> int | None:
    """M10. Nothing sends directly; everything is queued here first.

    Returns None when the idempotency key already exists, which is the
    duplicate signal AC-2 asserts on.
    """
    return await conn.fetchval(
        """
        insert into outbox (
            idempotency_key, target, body, reason, status, attempts,
            send_after, held_for_quiet_hours, run_id, correlation_id, created_at
        )
        values ($1, $2, $3, $4, $5, 0, $6, $7, $8, $9, $10)
        on conflict (idempotency_key) do nothing
        returning id
        """,
        idempotency_key,
        target,
        body,
        reason.value,
        OutboxStatus.QUEUED.value,
        send_after,
        held_for_quiet_hours,
        run_id,
        correlation_id,
        now,
    )


async def claim_next_outbox(conn: asyncpg.Connection, *, now: datetime) -> asyncpg.Record | None:
    """M11. Move one row into ``sending`` and return it.

    The caller commits this immediately, before the network call, so the
    ambiguous window spans exactly one round trip.
    """
    return await conn.fetchrow(
        """
        with ready as (
            select id from outbox
            where status = $2 and send_after <= $1
            order by send_after, id
            limit 1
            for update skip locked
        )
        update outbox o
        set status = $3, sending_since = $1, attempts = o.attempts + 1
        from ready r
        where o.id = r.id
        returning o.*
        """,
        now,
        OutboxStatus.QUEUED.value,
        OutboxStatus.SENDING.value,
    )


async def mark_outbox_sent(
    conn: asyncpg.Connection, outbox_id: int, *, provider_message_id: str, now: datetime
) -> None:
    await conn.execute(
        """
        update outbox
        set status = $1, provider_message_id = $2, sent_at = $3,
            sending_since = null, last_error = null
        where id = $4
        """,
        OutboxStatus.SENT.value,
        provider_message_id,
        now,
        outbox_id,
    )


async def mark_outbox_retry(
    conn: asyncpg.Connection,
    outbox_id: int,
    *,
    send_after: datetime,
    error: str,
    now: datetime,
    held: bool = False,
) -> None:
    await conn.execute(
        """
        update outbox
        set status = $1, send_after = $2, last_error = $3, sending_since = null,
            held_for_quiet_hours = $5
        where id = $4
        """,
        OutboxStatus.QUEUED.value,
        send_after,
        error[:500],
        outbox_id,
        held,
    )


async def mark_outbox_dead(
    conn: asyncpg.Connection, outbox_id: int, *, error: str, now: datetime
) -> None:
    await conn.execute(
        """
        update outbox
        set status = $1, last_error = $2, sending_since = null, dead_at = $3
        where id = $4
        """,
        OutboxStatus.DEAD.value,
        error[:500],
        now,
        outbox_id,
    )


async def reschedule_outbox(
    conn: asyncpg.Connection, outbox_id: int, *, send_after: datetime, held: bool
) -> None:
    await conn.execute(
        "update outbox set send_after = $1, held_for_quiet_hours = $2 where id = $3",
        send_after,
        held,
        outbox_id,
    )


async def due_queued_outbox(conn: asyncpg.Connection, *, now: datetime) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        select id, send_after from outbox
        where status = $1 and send_after <= $2
        order by send_after, id
        """,
        OutboxStatus.QUEUED.value,
        now,
    )


async def stuck_sending_rows(
    conn: asyncpg.Connection, *, now: datetime, threshold_seconds: int
) -> list[asyncpg.Record]:
    """ADR 0005 recovery path. Rows whose outcome is permanently unknowable."""
    return await conn.fetch(
        """
        select id, attempts, sending_since, target from outbox
        where status = $1 and sending_since is not null
          and sending_since <= $2::timestamptz - make_interval(secs => $3)
        order by id
        """,
        OutboxStatus.SENDING.value,
        now,
        float(threshold_seconds),
    )


async def requeue_ambiguous(
    conn: asyncpg.Connection, outbox_id: int, *, send_after: datetime, held: bool = False
) -> None:
    """Prefer redelivery over silent loss, per ADR 0005.

    The attempt counter is deliberately not incremented here. The attempt
    budget exists to stop hammering a broken endpoint, and an ambiguous send
    is not evidence of a broken endpoint.
    """
    await conn.execute(
        """
        update outbox
        set status = $1, send_after = $2, sending_since = null, held_for_quiet_hours = $4
        where id = $3
        """,
        OutboxStatus.QUEUED.value,
        send_after,
        outbox_id,
        held,
    )


async def requeue_without_consuming_attempt(
    conn: asyncpg.Connection,
    outbox_id: int,
    *,
    send_after: datetime,
    error: str,
    held: bool = False,
) -> None:
    """A credential failure must not burn the attempt budget.

    The failure handling table is explicit that a revoked bot token leaves
    queued messages queued. Counting those attempts would dead letter the
    backlog during an outage the user cannot act on any faster.
    """
    await conn.execute(
        """
        update outbox
        set status = $1, send_after = $2, sending_since = null, last_error = $3,
            attempts = greatest(attempts - 1, 0), held_for_quiet_hours = $5
        where id = $4
        """,
        OutboxStatus.QUEUED.value,
        send_after,
        error[:500],
        outbox_id,
        held,
    )


async def outbox_by_key(conn: asyncpg.Connection, key: str) -> asyncpg.Record | None:
    return await conn.fetchrow("select * from outbox where idempotency_key = $1", key)


# ------------------------------------------------------------------ runs


async def start_run(
    conn: asyncpg.Connection,
    *,
    run_id: uuid.UUID,
    trigger: str,
    batch_size: int,
    correlation_id: str | None,
    now: datetime,
) -> None:
    await conn.execute(
        """
        insert into runs (id, trigger, batch_size, status, started_at, correlation_id)
        values ($1, $2, $3, $4, $5, $6)
        """,
        run_id,
        trigger,
        batch_size,
        RunStatus.RUNNING.value,
        now,
        correlation_id,
    )


async def finish_run(
    conn: asyncpg.Connection,
    *,
    run_id: uuid.UUID,
    status: RunStatus,
    now: datetime,
    duration_ms: int,
    events_processed: int = 0,
    messages_queued: int = 0,
    timers_set: int = 0,
    error_class: str | None = None,
) -> None:
    """M15. The audit record PRD 7.2 requires.

    The model, token and cost columns stay null in Phase 1 by design: adding
    them later would mean migrating live history into permanently null rows.
    """
    await conn.execute(
        """
        update runs
        set status = $2, finished_at = $3, duration_ms = $4, events_processed = $5,
            messages_queued = $6, timers_set = $7, error_class = $8
        where id = $1
        """,
        run_id,
        status.value,
        now,
        duration_ms,
        events_processed,
        messages_queued,
        timers_set,
        error_class,
    )


async def last_successful_run(conn: asyncpg.Connection) -> asyncpg.Record | None:
    return await conn.fetchrow(
        """
        select id, finished_at, duration_ms, events_processed
        from runs where status = $1
        order by finished_at desc nulls last limit 1
        """,
        RunStatus.COMPLETED.value,
    )


async def count_runs(conn: asyncpg.Connection) -> int:
    return await conn.fetchval("select count(*) from runs")


# ---------------------------------------------------------- system state


async def get_state(conn: asyncpg.Connection, key: str) -> Any:
    """Decoded by the jsonb codec, so a stored string comes back as a string."""
    return await conn.fetchval("select value from system_state where key = $1", key)


async def set_state(conn: asyncpg.Connection, key: str, value: Any, *, now: datetime) -> None:
    await conn.execute(
        """
        insert into system_state (key, value, updated_at)
        values ($1, $2, $3)
        on conflict (key) do update set value = excluded.value, updated_at = excluded.updated_at
        """,
        key,
        value,
        now,
    )


# ---------------------------------------------------------------- health


async def health_counts(conn: asyncpg.Connection, *, now: datetime) -> dict[str, int]:
    row = await conn.fetchrow(
        """
        select
            (select count(*) from events where status in ('pending', 'claimed')) as inbox_depth,
            (select count(*) from events where status = 'dead') as dead_events,
            (select count(*) from outbox where status in ('queued', 'sending')) as outbox_depth,
            (select count(*) from outbox where status = 'dead') as dead_messages,
            (select count(*) from outbox where status = 'queued'
                and held_for_quiet_hours) as held_messages,
            (select count(*) from timers where status = 'pending' and due_at <= $1) as due_timers,
            (select count(*) from timers where status = 'pending') as pending_timers
        """,
        now,
    )
    return dict(row)  # type: ignore[arg-type]


async def fail_orphaned_runs(
    conn: asyncpg.Connection, run_ids: list[uuid.UUID], *, now: datetime
) -> list[uuid.UUID]:
    """Close out runs whose lease expired while they were still marked running."""
    rows = await conn.fetch(
        """
        update runs
        set status = $1, finished_at = $2, error_class = 'lease_expired'
        where id = any($3::uuid[]) and status = $4
        returning id
        """,
        RunStatus.FAILED.value,
        now,
        run_ids,
        RunStatus.RUNNING.value,
    )
    return [row["id"] for row in rows]
