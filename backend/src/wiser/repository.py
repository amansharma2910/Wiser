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
from decimal import Decimal
from typing import Any

import asyncpg

from wiser.models import (
    CourseRecord,
    CourseStatus,
    Decision,
    DomainOp,
    DomainWrite,
    EventKind,
    EventRecord,
    EventSource,
    EventStatus,
    Judge,
    MessageReason,
    ModelCallRecord,
    NormalisedUpdate,
    OutboxStatus,
    OversizePath,
    PlannerSession,
    PlannerStep,
    ReadListItem,
    ResearchUsage,
    RunStatus,
    SessionStatus,
    SyllabusStatus,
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
            status, attempts, correlation_id, created_at, available_at
        )
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, 0, $10, $11, $11)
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
            source, kind, timer_id, payload, status, attempts, correlation_id,
            created_at, available_at
        )
        values ($1, $2, $3, $4, $5, 0, $6, $7, $7)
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
            where (status = $3 and available_at <= $2)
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


async def release_events(
    conn: asyncpg.Connection,
    event_ids: list[int],
    *,
    available_at: datetime | None = None,
) -> None:
    """Return claimed events to pending without waiting for the lease.

    ADR 0006 parameter 14. Phase 1 released an event with nothing to stop the
    next one second poll reclaiming it, so five failures consumed the whole
    attempt budget in about five seconds. Harmless with a pure handler,
    dangerous once a vendor call sits inside one. ``available_at`` holds the
    event back for its backoff; omitting it keeps the Phase 1 behaviour for
    callers that genuinely want an immediate retry.
    """
    await conn.execute(
        """
        update events
        set status = $1, claimed_by = null, lease_expires_at = null,
            available_at = coalesce($3, available_at)
        where id = any($2::bigint[])
        """,
        EventStatus.PENDING.value,
        event_ids,
        available_at,
    )


async def insert_internal_event(
    conn: asyncpg.Connection,
    *,
    kind: EventKind,
    payload: dict[str, Any],
    chat_id: int | None,
    correlation_id: str | None,
    now: datetime,
) -> int:
    """ADR 0007 decision 2. A run writes its own continuation into the inbox.

    The worker's existing one second poll picks it up, which costs roughly
    four seconds per step against the thirty-four a timer would cost, because
    a timer waits for the next scheduler tick. This is the one place the inbox
    holds something that did not happen outside the system, and the
    ``internal`` source exists so that stays visible in the data.
    """
    return await conn.fetchval(
        """
        insert into events (
            source, kind, chat_id, payload, status, attempts, correlation_id,
            created_at, available_at
        )
        values ($1, $2, $3, $4, $5, 0, $6, $7, $7)
        returning id
        """,
        EventSource.INTERNAL.value,
        kind.value,
        chat_id,
        payload,
        EventStatus.PENDING.value,
        correlation_id,
        now,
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


async def cancel_timers(conn: asyncpg.Connection, *, session_id: int, now: datetime) -> int:
    """ADR 0007 decision 7. TimerStatus.CANCELLED has existed since the first
    migration and nothing has ever written it. The planner's abandon path in
    M13 is what needs it: a cancelled setup must leave no timer that fires
    into a conversation that ended.
    """
    rows = await conn.fetch(
        """
        update timers
        set status = $1, fired_at = $2
        where status = $3 and (payload ->> 'session_id')::bigint = $4
        returning id
        """,
        TimerStatus.CANCELLED.value,
        now,
        TimerStatus.PENDING.value,
        session_id,
    )
    return len(rows)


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
    model: str | None = None,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    cost_usd: Decimal | None = None,
) -> None:
    """M15. The audit record PRD 7.2 requires.

    The model, token and cost columns were created by the first migration and
    left null throughout Phase 1 on purpose, so this phase would not have to
    migrate live history into permanently null rows. They are filled from the
    spend ledger at the end of a run, per the gateway plan's M4.
    """
    await conn.execute(
        """
        update runs
        set status = $2, finished_at = $3, duration_ms = $4, events_processed = $5,
            messages_queued = $6, timers_set = $7, error_class = $8,
            model = $9, tokens_in = $10, tokens_out = $11, cost_usd = $12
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
        model,
        tokens_in,
        tokens_out,
        cost_usd,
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


# ---------------------------------------------------------------------------
# Phase 2. Planner sessions, courses, syllabus versions, read list, spend.
#
# These statements stay in this module for the reason the file docstring
# gives: the four modules share a schema, not code paths. The worker reaches
# domain state only through ``apply_domain_write`` at the bottom of this
# section, which is what keeps ADR 0007 decision 5 true in practice.
# ---------------------------------------------------------------------------


def _as_session(row: asyncpg.Record) -> PlannerSession:
    return PlannerSession(
        id=row["id"],
        budget_scope=row["budget_scope"],
        chat_id=row["chat_id"],
        status=SessionStatus(row["status"]),
        step=PlannerStep(row["step"]),
        step_attempts=row["step_attempts"],
        intake=row["intake"] if isinstance(row["intake"], dict) else json.loads(row["intake"]),
        data=row["data"] if isinstance(row["data"], dict) else json.loads(row["data"]),
        revisions=row["revisions"],
        usage=ResearchUsage(
            searches=row["searches_used"],
            retrievals=row["retrievals_used"],
            judgements=row["judgements_used"],
        ),
        ceiling_usd=row["ceiling_usd"],
        paused_at=row["paused_at"],
        paused_reason=row["paused_reason"],
        last_error=row["last_error"],
        course_id=row["course_id"],
        correlation_id=row["correlation_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


OPEN_SESSION_STATUSES = (
    SessionStatus.INTAKE.value,
    SessionStatus.PLANNING.value,
    SessionStatus.AWAITING_APPROVAL.value,
    SessionStatus.PAUSED.value,
)


async def insert_planner_session(
    conn: asyncpg.Connection,
    *,
    budget_scope: str,
    chat_id: int,
    correlation_id: str | None,
    now: datetime,
) -> int | None:
    """Open a setup conversation. Returns None when one is already open.

    CP-AC-14 is enforced by the partial unique index rather than by this
    query, so two requests racing produce one session and one refusal even
    though the advisory lock already makes that race impossible today.
    """
    try:
        return await conn.fetchval(
            """
            insert into planner_sessions (
                budget_scope, chat_id, status, step, correlation_id, created_at, updated_at
            )
            values ($1, $2, $3, $4, $5, $6, $6)
            returning id
            """,
            budget_scope,
            chat_id,
            SessionStatus.INTAKE.value,
            PlannerStep.COLLECT_INTAKE.value,
            correlation_id,
            now,
        )
    except asyncpg.UniqueViolationError:
        return None


async def open_planner_session(conn: asyncpg.Connection) -> PlannerSession | None:
    """The one setup conversation that is still open, if there is one."""
    row = await conn.fetchrow(
        """
        select * from planner_sessions
        where status = any($1::text[])
        order by id desc limit 1
        """,
        list(OPEN_SESSION_STATUSES),
    )
    return _as_session(row) if row else None


async def planner_session_by_id(conn: asyncpg.Connection, session_id: int) -> PlannerSession | None:
    row = await conn.fetchrow("select * from planner_sessions where id = $1", session_id)
    return _as_session(row) if row else None


async def planner_session_by_scope(conn: asyncpg.Connection, scope: str) -> PlannerSession | None:
    row = await conn.fetchrow("select * from planner_sessions where budget_scope = $1", scope)
    return _as_session(row) if row else None


async def save_planner_session(
    conn: asyncpg.Connection,
    *,
    session_id: int,
    status: SessionStatus,
    step: PlannerStep,
    step_attempts: int,
    intake: dict[str, Any],
    data: dict[str, Any],
    revisions: int,
    usage: ResearchUsage,
    ceiling_usd: Decimal | None,
    paused_at: datetime | None,
    paused_reason: str | None,
    last_error: str | None,
    course_id: int | None,
    now: datetime,
) -> None:
    """The whole record, rewritten. Idempotent because it is a full overwrite
    derived from the step result, which is what M11 requires of every write a
    step makes."""
    await conn.execute(
        """
        update planner_sessions
        set status = $2, step = $3, step_attempts = $4, intake = $5, data = $6,
            revisions = $7, searches_used = $8, retrievals_used = $9, judgements_used = $10,
            ceiling_usd = $11, paused_at = $12, paused_reason = $13, last_error = $14,
            course_id = coalesce($15, course_id), updated_at = $16
        where id = $1
        """,
        session_id,
        status.value,
        step.value,
        step_attempts,
        intake,
        data,
        revisions,
        usage.searches,
        usage.retrievals,
        usage.judgements,
        ceiling_usd,
        paused_at,
        paused_reason,
        last_error,
        course_id,
        now,
    )


# ---------------------------------------------------------------- courses


def _as_course(row: asyncpg.Record) -> CourseRecord:
    return CourseRecord(
        id=row["id"],
        budget_scope=row["budget_scope"],
        concept=row["concept"],
        level=row["level"],
        goal=row["goal"],
        minutes_per_day=row["minutes_per_day"],
        start_date=row["start_date"],
        estimated_end_date=row["estimated_end_date"],
        estimated_days=row["estimated_days"],
        status=CourseStatus(row["status"]),
        syllabus_version=row["syllabus_version"],
        over_three_weeks_ack=row["over_three_weeks_ack"],
        oversize_path=OversizePath(row["oversize_path"]) if row["oversize_path"] else None,
        markdown_path=row["markdown_path"],
        active_days=row["active_days"],
    )


async def live_course(conn: asyncpg.Connection) -> CourseRecord | None:
    """The one active or paused course, if there is one. PRD section 1."""
    row = await conn.fetchrow(
        "select * from courses where status = any($1::text[]) limit 1",
        [CourseStatus.ACTIVE.value, CourseStatus.PAUSED.value],
    )
    return _as_course(row) if row else None


async def course_by_id(conn: asyncpg.Connection, course_id: int) -> CourseRecord | None:
    row = await conn.fetchrow("select * from courses where id = $1", course_id)
    return _as_course(row) if row else None


async def course_topics(conn: asyncpg.Connection, course_id: int) -> list[asyncpg.Record]:
    return await conn.fetch(
        "select * from topics where course_id = $1 order by position", course_id
    )


async def course_subtopics(conn: asyncpg.Connection, course_id: int) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        select s.* from subtopics s
        join topics t on t.id = s.topic_id
        where t.course_id = $1
        order by t.position, s.position
        """,
        course_id,
    )


async def set_course_status(
    conn: asyncpg.Connection, course_id: int, *, status: CourseStatus, now: datetime
) -> None:
    await conn.execute(
        "update courses set status = $2, updated_at = $3 where id = $1",
        course_id,
        status.value,
        now,
    )


# ------------------------------------------------------ syllabus versions


async def syllabus_version(
    conn: asyncpg.Connection, *, session_id: int, version: int
) -> asyncpg.Record | None:
    return await conn.fetchrow(
        "select * from syllabus_versions where session_id = $1 and version = $2",
        session_id,
        version,
    )


async def syllabus_versions(conn: asyncpg.Connection, session_id: int) -> list[asyncpg.Record]:
    return await conn.fetch(
        "select * from syllabus_versions where session_id = $1 order by version",
        session_id,
    )


# -------------------------------------------------------------- read list


def _as_read_list_item(row: asyncpg.Record) -> ReadListItem:
    return ReadListItem(
        topic_index=row["topic_index"],
        url=row["url"],
        url_canonical=row["url_canonical"],
        domain=row["domain"],
        decision=Decision(row["decision"]),
        reason=row["reason"],
        judge=Judge(row["judge"]),
        title=row["title"],
        extract=row["extract"],
        extract_truncated=row["extract_truncated"],
        published_at=row["published_at"],
        paywalled=row["paywalled"],
        score=row["score"],
        score_relative=row["score_relative"],
        retrieved_at=row["retrieved_at"],
    )


async def read_list_for_session(
    conn: asyncpg.Connection, session_id: int, *, accepted_only: bool = False
) -> list[ReadListItem]:
    rows = await conn.fetch(
        f"""
        select * from read_list_items
        where session_id = $1 {"and decision = 'accepted'" if accepted_only else ""}
        order by topic_index, id
        """,
        session_id,
    )
    return [_as_read_list_item(row) for row in rows]


async def accepted_domain_counts(conn: asyncpg.Connection, session_id: int) -> dict[str, int]:
    """M6. The per-course domain cap counts accepted items only: a rejected
    candidate from a domain has cost the course nothing."""
    rows = await conn.fetch(
        """
        select domain, count(*) as n from read_list_items
        where session_id = $1 and decision = 'accepted'
        group by domain
        """,
        session_id,
    )
    return {row["domain"]: row["n"] for row in rows}


async def seen_canonical_urls(conn: asyncpg.Connection, session_id: int) -> set[str]:
    rows = await conn.fetch(
        "select url_canonical from read_list_items where session_id = $1", session_id
    )
    return {row["url_canonical"] for row in rows}


# ----------------------------------------------------------- spend ledger


async def insert_model_call(conn: asyncpg.Connection, record: ModelCallRecord, *, now: datetime):
    """ADR 0008's amendment. Written in its own transaction as soon as a call
    returns, independently of whether the run later commits.

    The ceiling is enforced from recorded spend, so recording spend only on a
    successful run would mean a repeating crash spends on every attempt and
    trips nothing. That is the exact scenario the ceiling exists for. The
    table is append only and is never read back as domain state, which keeps
    the scope of this exception to ADR 0007 as narrow as it can be.
    """
    return await conn.fetchval(
        """
        insert into model_calls (
            budget_scope, run_id, task_slot, model, tokens_in, tokens_out,
            cost_usd, cost_source, latency_ms, attempts, outcome, error_class,
            correlation_id, created_at
        )
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
        returning id
        """,
        record.budget_scope,
        record.run_id,
        str(record.task_slot),
        record.model,
        record.usage.tokens_in,
        record.usage.tokens_out,
        record.usage.cost_usd,
        record.usage.cost_source.value,
        record.latency_ms,
        record.attempts,
        record.outcome.value,
        record.error_class,
        record.correlation_id,
        now,
    )


async def scope_spend(conn: asyncpg.Connection, budget_scope: str) -> Decimal:
    """Recorded spend for one course or setup session.

    Unknown costs are null and sum to nothing, which understates spend rather
    than inventing it. That is the honest direction to be wrong in for a
    control, and the unknown rows are visible in the ledger.
    """
    value = await conn.fetchval(
        "select coalesce(sum(cost_usd), 0) from model_calls where budget_scope = $1",
        budget_scope,
    )
    return Decimal(value or 0)


async def spend_between(conn: asyncpg.Connection, *, start: datetime, end: datetime) -> Decimal:
    value = await conn.fetchval(
        "select coalesce(sum(cost_usd), 0) from model_calls where created_at >= $1 "
        "and created_at < $2",
        start,
        end,
    )
    return Decimal(value or 0)


async def run_spend(conn: asyncpg.Connection, run_id: uuid.UUID) -> asyncpg.Record | None:
    """What one run spent, for the ``runs`` columns Phase 1 left null."""
    return await conn.fetchrow(
        """
        select
            count(*) as calls,
            count(distinct model) as models,
            min(model) as model,
            sum(tokens_in) as tokens_in,
            sum(tokens_out) as tokens_out,
            sum(cost_usd) as cost_usd
        from model_calls where run_id = $1
        """,
        run_id,
    )


async def spend_by_day(
    conn: asyncpg.Connection, *, now: datetime, days: int = 30
) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        select date_trunc('day', created_at) as day,
               count(*) as calls,
               sum(tokens_in) as tokens_in,
               sum(tokens_out) as tokens_out,
               sum(cost_usd) as cost_usd,
               count(*) filter (where cost_source = 'unknown') as unpriced
        from model_calls
        where created_at >= $1::timestamptz - make_interval(days => $2)
        group by 1 order by 1 desc
        """,
        now,
        days,
    )


async def spend_by_scope(conn: asyncpg.Connection) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        select m.budget_scope,
               c.id as course_id,
               count(*) as calls,
               sum(m.cost_usd) as cost_usd,
               count(*) filter (where m.cost_source = 'unknown') as unpriced
        from model_calls m
        left join courses c on c.budget_scope = m.budget_scope
        group by 1, 2 order by 4 desc nulls last
        """
    )


# --------------------------------------------------- the domain write path


async def _write_save_session(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await save_planner_session(
        conn,
        session_id=payload["session_id"],
        status=SessionStatus(payload["status"]),
        step=PlannerStep(payload["step"]),
        step_attempts=payload.get("step_attempts", 0),
        intake=payload.get("intake", {}),
        data=payload.get("data", {}),
        revisions=payload.get("revisions", 0),
        usage=ResearchUsage(**payload.get("usage", {})),
        ceiling_usd=Decimal(payload["ceiling_usd"]) if payload.get("ceiling_usd") else None,
        paused_at=payload.get("paused_at"),
        paused_reason=payload.get("paused_reason"),
        last_error=payload.get("last_error"),
        course_id=payload.get("course_id"),
        now=now,
    )


async def _write_save_syllabus_version(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await conn.execute(
        """
        insert into syllabus_versions (
            session_id, version, status, content, presented_at, created_at
        )
        values ($1, $2, $3, $4, $5, $6)
        on conflict (session_id, version) do update
        set status = excluded.status, content = excluded.content
        """,
        payload["session_id"],
        payload["version"],
        payload.get("status", SyllabusStatus.PRESENTED.value),
        payload["content"],
        payload.get("presented_at", now),
        now,
    )


async def _write_supersede_syllabus_versions(conn, payload: dict[str, Any], *, now: datetime):
    """M8. A revision supersedes rather than edits, so what was offered stays
    on the record."""
    await conn.execute(
        """
        update syllabus_versions
        set status = $1, superseded_at = $2
        where session_id = $3 and version < $4 and status = $5
        """,
        SyllabusStatus.SUPERSEDED.value,
        now,
        payload["session_id"],
        payload["version"],
        SyllabusStatus.PRESENTED.value,
    )


async def _write_save_read_list_item(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """Idempotent by the unique index on (session_id, url_canonical), which is
    also MR-AC-6: the same page surfaced for two topics is stored once."""
    await conn.execute(
        """
        insert into read_list_items (
            session_id, topic_index, url, url_canonical, domain, title, extract,
            extract_truncated, published_at, paywalled, score, score_relative,
            decision, reason, judge, retrieved_at, created_at
        )
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17)
        on conflict (session_id, url_canonical) do nothing
        """,
        payload["session_id"],
        payload["topic_index"],
        payload["url"],
        payload["url_canonical"],
        payload["domain"],
        payload.get("title"),
        payload.get("extract"),
        payload.get("extract_truncated", False),
        payload.get("published_at"),
        payload.get("paywalled", False),
        payload.get("score"),
        payload.get("score_relative"),
        payload["decision"],
        payload["reason"],
        payload["judge"],
        payload.get("retrieved_at"),
        now,
    )


async def _write_create_course(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """CP-AC-5 and M11. The whole course in one idempotent write.

    Keyed on the session rather than on the run, so a step that executes twice
    produces one course. Every child insert is keyed the same way, which is
    what lets ``crash_mid_step`` and ``crash_after_markdown`` be armed without
    producing a second syllabus or a duplicated topic list.
    """
    course_id = await conn.fetchval(
        """
        insert into courses (
            budget_scope, session_id, concept, level, goal, minutes_per_day,
            start_date, estimated_end_date, estimated_days, status,
            over_three_weeks_ack, oversize_path, syllabus_version, markdown_path,
            approved_at, created_at, updated_at, active_days
        )
        values (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $15, $15, $16
        )
        on conflict (session_id) do nothing
        returning id
        """,
        payload["budget_scope"],
        payload["session_id"],
        payload["concept"],
        payload["level"],
        payload["goal"],
        payload["minutes_per_day"],
        payload["start_date"],
        payload["estimated_end_date"],
        payload["estimated_days"],
        CourseStatus.ACTIVE.value,
        payload.get("over_three_weeks_ack", False),
        payload.get("oversize_path"),
        payload["syllabus_version"],
        payload.get("markdown_path"),
        now,
        # Courses planned before v2 carry no value, and mean every day.
        int(payload.get("active_days", 7)),
    )
    if course_id is None:
        course_id = await conn.fetchval(
            "select id from courses where session_id = $1", payload["session_id"]
        )

    for topic in payload.get("topics", []):
        topic_id = await conn.fetchval(
            """
            insert into topics (course_id, position, title, summary, scheduled_day, created_at)
            values ($1, $2, $3, $4, $5, $6)
            on conflict (course_id, position) do nothing
            returning id
            """,
            course_id,
            topic["position"],
            topic["title"],
            topic.get("summary"),
            topic["scheduled_day"],
            now,
        )
        if topic_id is None:
            topic_id = await conn.fetchval(
                "select id from topics where course_id = $1 and position = $2",
                course_id,
                topic["position"],
            )
        for subtopic in topic.get("subtopics", []):
            await conn.execute(
                """
                insert into subtopics (topic_id, position, title, created_at)
                values ($1, $2, $3, $4)
                on conflict (topic_id, position) do nothing
                """,
                topic_id,
                subtopic["position"],
                subtopic["title"],
                now,
            )
        # The read list is attached by topic index, which is how the
        # researcher recorded it before any topic row existed.
        await conn.execute(
            """
            update read_list_items
            set course_id = $1, topic_id = $2
            where session_id = $3 and topic_index = $4
            """,
            course_id,
            topic_id,
            payload["session_id"],
            topic["position"],
        )

    await conn.execute(
        """
        update syllabus_versions set status = $1
        where session_id = $2 and version = $3
        """,
        SyllabusStatus.APPROVED.value,
        payload["session_id"],
        payload["syllabus_version"],
    )
    await conn.execute(
        "update planner_sessions set course_id = $1, updated_at = $2 where id = $3",
        course_id,
        now,
        payload["session_id"],
    )


async def _write_enqueue_continuation(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await insert_internal_event(
        conn,
        kind=EventKind.CONTINUATION,
        payload=payload["payload"],
        chat_id=payload.get("chat_id"),
        correlation_id=payload.get("correlation_id"),
        now=now,
    )


async def _write_cancel_timers(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await cancel_timers(conn, session_id=payload["session_id"], now=now)


_DOMAIN_WRITERS = {
    DomainOp.SAVE_SESSION: _write_save_session,
    DomainOp.SAVE_SYLLABUS_VERSION: _write_save_syllabus_version,
    DomainOp.SUPERSEDE_SYLLABUS_VERSIONS: _write_supersede_syllabus_versions,
    DomainOp.SAVE_READ_LIST_ITEM: _write_save_read_list_item,
    DomainOp.CREATE_COURSE: _write_create_course,
    DomainOp.ENQUEUE_CONTINUATION: _write_enqueue_continuation,
    DomainOp.CANCEL_TIMERS: _write_cancel_timers,
}


async def apply_domain_write(
    conn: asyncpg.Connection, write: DomainWrite, *, now: datetime
) -> None:
    """ADR 0007 decision 5. The only route from a handler to domain state.

    The worker calls this inside the transaction it already owns, so a
    planner write lands with the outbox write, the timer write, the event
    completion and the run record or lands not at all. An unrecognised op
    raises, which fails the run loudly rather than dropping a write.
    """
    writer = _DOMAIN_WRITERS.get(write.op)
    if writer is None:
        raise ValueError(f"unknown domain write op {write.op!r}")
    await writer(conn, write.payload, now=now)


# Rows truncated between integration tests. ADR 0007 records that nothing
# detects an omission here, so the list lives beside the statements rather
# than only in the test fixture, and a static test asserts the two agree.
ALL_TABLES = (
    "events",
    "timers",
    "outbox",
    "runs",
    "system_state",
    "planner_sessions",
    "courses",
    "topics",
    "subtopics",
    "syllabus_versions",
    "read_list_items",
    "model_calls",
)
