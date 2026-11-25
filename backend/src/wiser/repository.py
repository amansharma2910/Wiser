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
from datetime import date, datetime, timedelta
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
    FactKind,
    GradeBand,
    Judge,
    LearnerFact,
    LearningSession,
    LearningStatus,
    LearningStep,
    MessageReason,
    ModelCallRecord,
    NormalisedUpdate,
    OutboxStatus,
    OversizePath,
    PlannerSession,
    PlannerStep,
    QuestionFormat,
    QuizAnswer,
    QuizQuestion,
    ReadListItem,
    ResearchUsage,
    ReviewState,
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
    "voice_duration_secs",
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
        voice_duration_secs=row["voice_duration_secs"]
        if "voice_duration_secs" in row.keys()
        else None,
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
            status, attempts, correlation_id, created_at, available_at, voice_duration_secs
        )
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, 0, $10, $11, $11, $12)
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
        update.voice_duration_secs,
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


async def cancel_timers(
    conn: asyncpg.Connection,
    *,
    now: datetime,
    session_id: int | None = None,
    kind: str | None = None,
    course_id: int | None = None,
) -> int:
    """ADR 0007 decision 7. TimerStatus.CANCELLED has existed since the first
    migration and nothing has ever written it. The planner's abandon path in
    M13 is what needs it: a cancelled setup must leave no timer that fires
    into a conversation that ended.

    ADR 0011 decision 5 adds the kind filter. Before it, a planner cancel
    matched any timer whose payload happened to carry the same session_id,
    whatever its kind. Session timers are keyed on ``course_id`` instead, so
    the two machines can never cancel each other's timers.
    """
    if session_id is None and course_id is None:
        raise ValueError("cancel_timers needs a session_id or a course_id")
    rows = await conn.fetch(
        """
        update timers
        set status = $1, fired_at = $2
        where status = $3
          and ($4::text is null or kind = $4)
          and ($5::bigint is null or (payload ->> 'session_id')::bigint = $5)
          and ($6::bigint is null or (payload ->> 'course_id')::bigint = $6)
        returning id
        """,
        TimerStatus.CANCELLED.value,
        now,
        TimerStatus.PENDING.value,
        kind,
        session_id,
        course_id,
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
    quiet_hours_exempt: bool = False,
) -> int | None:
    """M10. Nothing sends directly; everything is queued here first.

    Returns None when the idempotency key already exists, which is the
    duplicate signal AC-2 asserts on.
    """
    return await conn.fetchval(
        """
        insert into outbox (
            idempotency_key, target, body, reason, status, attempts,
            send_after, held_for_quiet_hours, run_id, correlation_id, created_at,
            quiet_hours_exempt
        )
        values ($1, $2, $3, $4, $5, 0, $6, $7, $8, $9, $10, $11)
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
        quiet_hours_exempt,
    )


async def claim_next_outbox(
    conn: asyncpg.Connection, *, now: datetime, exempt_only: bool = False
) -> asyncpg.Record | None:
    """M11. Move one row into ``sending`` and return it.

    The caller commits this immediately, before the network call, so the
    ambiguous window spans exactly one round trip. Inside quiet hours the
    sender claims only rows ADR 0014 exempted.
    """
    return await conn.fetchrow(
        """
        with ready as (
            select id from outbox
            where status = $2 and send_after <= $1 and ($4 = false or quiet_hours_exempt)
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
        exempt_only,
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
        where status = $1 and send_after <= $2 and not quiet_hours_exempt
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


async def record_search_call(
    conn: asyncpg.Connection,
    *,
    provider: str,
    fallback: bool,
    outcome: str,
    hits: int,
    latency_ms: int,
    now: datetime,
) -> None:
    """Search-fallback S2. One provider call, never its query."""
    await conn.execute(
        """
        insert into search_calls (provider, fallback, outcome, hits, latency_ms, created_at)
        values ($1, $2, $3, $4, $5, $6)
        """,
        provider,
        fallback,
        outcome,
        hits,
        latency_ms,
        now,
    )


async def search_counts(conn: asyncpg.Connection, *, since: datetime) -> dict[str, int]:
    """Search-fallback S2. Calls since an instant: served by each provider
    (an answer, with hits or none) and failed (an error from either)."""
    row = await conn.fetchrow(
        """
        select
            count(*) filter (where provider = 'exa' and outcome in ('ok', 'empty')) as exa,
            count(*) filter (where provider = 'octen' and outcome in ('ok', 'empty')) as octen,
            count(*) filter (where outcome in ('transient', 'auth')) as failed,
            count(*) filter (where outcome = 'empty') as empty
        from search_calls where created_at >= $1
        """,
        since,
    )
    return {key: int(row[key] or 0) for key in ("exa", "octen", "failed", "empty")}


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
        chat_id=row["chat_id"],
        paused_at=row["paused_at"],
        paused_reason=row["paused_reason"],
        run_scope=row["run_scope"],
        run_ceiling_usd=row["run_ceiling_usd"],
        end_requested_at=row["end_requested_at"],
        ended_at=row["ended_at"],
        spend_paused_seconds=row["spend_paused_seconds"],
        approved_at=row["approved_at"],
        session_id=row["session_id"],
        pending_request=row["pending_request"],
        next_weekly_at=row["next_weekly_at"],
        review_cap=row["review_cap"],
        first_estimated_days=row["first_estimated_days"],
        first_end_date=row["first_end_date"],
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
            decision, reason, judge, retrieved_at, created_at, provider
        )
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)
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
        payload.get("provider", "exa"),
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
            approved_at, created_at, updated_at, active_days,
            chat_id, run_scope, run_ceiling_usd, first_estimated_days, first_end_date
        )
        values (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $15, $15, $16,
            $17, $18, $19, $9, $8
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
        # ADR 0011 decision 8 and ADR 0012. Absent from a payload written
        # before Phase 3, which leaves a course the session engine can still
        # read but not message until it is given a chat.
        payload.get("chat_id"),
        payload.get("run_scope"),
        Decimal(str(payload["run_ceiling_usd"])) if payload.get("run_ceiling_usd") else None,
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
    await cancel_timers(
        conn,
        now=now,
        session_id=payload.get("session_id"),
        kind=payload.get("kind"),
        course_id=payload.get("course_id"),
    )


# ================================================================ Phase 3
# The session engine, quiz engine, memory layer and slot picker. ADR 0011
# decision 9 names the tables; every write below is a DomainWrite applied in
# the run transaction, as the planner's are.


def _as_learning_session(row: asyncpg.Record) -> LearningSession:
    return LearningSession(
        id=row["id"],
        course_id=row["course_id"],
        session_index=row["session_index"],
        topic_position=row["topic_position"],
        status=LearningStatus(row["status"]),
        step=LearningStep(row["step"]),
        planned_date=row["planned_date"],
        first_delivered_at=row["first_delivered_at"],
        started_at=row["started_at"],
        closed_at=row["closed_at"],
        missed=row["missed"],
        slot_source=row["slot_source"],
        step_attempts=row["step_attempts"],
        last_error=row["last_error"],
        data=dict(row["data"] or {}),
        last_progress_at=row["last_progress_at"],
    )


async def open_learning_session(conn: asyncpg.Connection, course_id: int) -> LearningSession | None:
    row = await conn.fetchrow(
        "select * from learning_sessions where course_id = $1 and status = $2",
        course_id,
        LearningStatus.OPEN.value,
    )
    return _as_learning_session(row) if row else None


async def learning_session_by_index(
    conn: asyncpg.Connection, course_id: int, session_index: int
) -> LearningSession | None:
    row = await conn.fetchrow(
        "select * from learning_sessions where course_id = $1 and session_index = $2",
        course_id,
        session_index,
    )
    return _as_learning_session(row) if row else None


async def learning_sessions(conn: asyncpg.Connection, course_id: int) -> list[LearningSession]:
    rows = await conn.fetch(
        "select * from learning_sessions where course_id = $1 order by session_index",
        course_id,
    )
    return [_as_learning_session(row) for row in rows]


def _as_question(row: asyncpg.Record) -> QuizQuestion:
    return QuizQuestion(
        id=row["id"],
        session_id=row["session_id"],
        position=row["position"],
        topic_position=row["topic_position"],
        format=QuestionFormat(row["format"]),
        is_review=row["is_review"],
        prompt=row["prompt"],
        answer_key=row["answer_key"],
        options=list(row["options"]) if row["options"] is not None else None,
        rubric=list(row["rubric"] or []),
        reference=row["reference"],
        grounded=row["grounded"],
        asked_at=row["asked_at"],
    )


async def session_questions(conn: asyncpg.Connection, session_id: int) -> list[QuizQuestion]:
    rows = await conn.fetch(
        "select * from quiz_questions where session_id = $1 order by position", session_id
    )
    return [_as_question(row) for row in rows]


def _as_answer(row: asyncpg.Record) -> QuizAnswer:
    return QuizAnswer(
        id=row["id"],
        question_id=row["question_id"],
        answer=row["answer"],
        inbound_at=row["inbound_at"],
        messages_joined=row["messages_joined"],
        band=GradeBand(row["band"]) if row["band"] else None,
        score=row["score"],
        feedback=row["feedback"],
        graded_via=row["graded_via"],
        graded_at=row["graded_at"],
        grading_attempts=row["grading_attempts"],
        disputed_at=row["disputed_at"],
    )


async def session_answers(conn: asyncpg.Connection, session_id: int) -> dict[int, QuizAnswer]:
    """Answers keyed by question id."""
    rows = await conn.fetch(
        """
        select a.* from quiz_answers a
        join quiz_questions q on q.id = a.question_id
        where q.session_id = $1
        """,
        session_id,
    )
    return {row["question_id"]: _as_answer(row) for row in rows}


async def latest_graded_answer(conn: asyncpg.Connection, course_id: int) -> asyncpg.Record | None:
    """The most recent grade, for a dispute (quiz-engine S1)."""
    return await conn.fetchrow(
        """
        select a.id, a.band, q.format from quiz_answers a
        join quiz_questions q on q.id = a.question_id
        join learning_sessions s on s.id = q.session_id
        where s.course_id = $1 and a.band is not null
        order by a.graded_at desc, a.id desc
        limit 1
        """,
        course_id,
    )


async def course_scores(conn: asyncpg.Connection, course_id: int) -> list[asyncpg.Record]:
    """Every graded answer with its session, for the closing summary."""
    return await conn.fetch(
        """
        select s.session_index, q.topic_position, q.is_review, a.score, a.band
        from quiz_answers a
        join quiz_questions q on q.id = a.question_id
        join learning_sessions s on s.id = q.session_id
        where s.course_id = $1 and a.band is not null
        order by s.session_index, q.position
        """,
        course_id,
    )


def _as_review(row: asyncpg.Record) -> ReviewState:
    return ReviewState(
        course_id=row["course_id"],
        topic_position=row["topic_position"],
        box=row["box"],
        due_date=row["due_date"],
        last_band=GradeBand(row["last_band"]) if row["last_band"] else None,
        last_format=row["last_format"],
    )


async def review_states(conn: asyncpg.Connection, course_id: int) -> list[ReviewState]:
    rows = await conn.fetch(
        "select * from review_state where course_id = $1 order by topic_position", course_id
    )
    return [_as_review(row) for row in rows]


async def last_miss_feedback(
    conn: asyncpg.Connection, course_id: int, topic_position: int
) -> str | None:
    """Memory-layer M6. The feedback on the latest wrong or partial answer on
    a topic, recorded as an explanation that worked once a review of it is
    answered correct."""
    return await conn.fetchval(
        """
        select a.feedback from quiz_answers a
        join quiz_questions q on q.id = a.question_id
        join learning_sessions s on s.id = q.session_id
        where s.course_id = $1 and q.topic_position = $2 and a.band in ('wrong', 'partial')
          and a.feedback is not null
        order by a.graded_at desc, a.id desc
        limit 1
        """,
        course_id,
        topic_position,
    )


async def topic_reading(
    conn: asyncpg.Connection, course_id: int, topic_position: int
) -> list[asyncpg.Record]:
    """The verified reading a session teaches from, never refetched (M4)."""
    return await conn.fetch(
        """
        select r.id, r.url, r.title, r.extract, r.extract_truncated
        from read_list_items r
        join topics t on t.id = r.topic_id
        where r.course_id = $1 and t.position = $2 and r.decision = 'accepted'
          and not r.not_recommended
        order by r.id
        """,
        course_id,
        topic_position,
    )


def _as_fact(row: asyncpg.Record) -> LearnerFact:
    return LearnerFact(
        id=row["id"],
        kind=FactKind(row["kind"]),
        fact=row["fact"],
        course_id=row["course_id"],
        topic_position=row["topic_position"],
        mem0_id=row["mem0_id"],
        synced_at=row["synced_at"],
        sync_attempts=row["sync_attempts"],
        forgotten_at=row["forgotten_at"],
        mem0_deleted_at=row["mem0_deleted_at"],
        created_at=row["created_at"],
    )


async def facts_for_topic(
    conn: asyncpg.Connection, *, course_id: int, topic_position: int | None, limit: int
) -> list[LearnerFact]:
    """ADR 0013 decision 4's fallback: topic-keyed recall from the record.

    A topic's facts from this course, then preferences from any course
    (memory-layer S3), newest first, never anything forgotten.
    """
    rows = await conn.fetch(
        """
        select * from learner_facts
        where forgotten_at is null
          and (
            (course_id = $1 and ($2::int is null or topic_position = $2))
            or kind = 'preference'
          )
        order by (kind = 'preference'), created_at desc, id desc
        limit $3
        """,
        course_id,
        topic_position,
        limit,
    )
    return [_as_fact(row) for row in rows]


async def facts_by_ids(conn: asyncpg.Connection, ids: list[int]) -> list[LearnerFact]:
    rows = await conn.fetch(
        "select * from learner_facts where id = any($1::bigint[]) and forgotten_at is null",
        ids,
    )
    return [_as_fact(row) for row in rows]


async def all_facts(conn: asyncpg.Connection) -> list[LearnerFact]:
    rows = await conn.fetch(
        "select * from learner_facts where forgotten_at is null order by kind, created_at, id"
    )
    return [_as_fact(row) for row in rows]


async def facts_due_for_sync(
    conn: asyncpg.Connection, *, now: datetime, limit: int
) -> list[LearnerFact]:
    rows = await conn.fetch(
        """
        select * from learner_facts
        where synced_at is null and forgotten_at is null and next_sync_at <= $1
        order by next_sync_at, id
        limit $2
        """,
        now,
        limit,
    )
    return [_as_fact(row) for row in rows]


async def facts_due_for_delete(conn: asyncpg.Connection, *, limit: int) -> list[LearnerFact]:
    rows = await conn.fetch(
        """
        select * from learner_facts
        where forgotten_at is not null and mem0_id is not null and mem0_deleted_at is null
        order by forgotten_at, id
        limit $1
        """,
        limit,
    )
    return [_as_fact(row) for row in rows]


async def calendar_connection(conn: asyncpg.Connection) -> asyncpg.Record | None:
    return await conn.fetchrow("select * from calendar_connections where id = 1")


async def _write_calendar_pending(conn: asyncpg.Connection, p: dict[str, Any], *, now) -> None:
    """ADR 0023 decision 3. A connection started from the dashboard and not
    yet active. An existing connection keeps working meanwhile."""
    await conn.execute(
        """
        insert into calendar_connections (id, provider, pending_account_id, composio_user_id)
        values (1, 'composio', $1, $2)
        on conflict (id) do update
        set pending_account_id = excluded.pending_account_id,
            composio_user_id = excluded.composio_user_id
        """,
        p["account_id"],
        p["user_id"],
    )


async def _write_calendar_connected(conn: asyncpg.Connection, p: dict[str, Any], *, now) -> None:
    """ADR 0023 decision 3, applied idempotently: a repeat for the account
    already connected changes nothing."""
    await conn.execute(
        """
        insert into calendar_connections (
            id, provider, connected_account_id, composio_user_id, connected_at
        ) values (1, 'composio', $1, $2, $3)
        on conflict (id) do update
        set connected_account_id = excluded.connected_account_id,
            composio_user_id = excluded.composio_user_id,
            connected_at = excluded.connected_at,
            pending_account_id = null,
            reconnect_requested_at = null,
            busy_calendars = null
        where calendar_connections.connected_account_id
            is distinct from excluded.connected_account_id
        """,
        p["account_id"],
        p["user_id"],
        now,
    )
    await conn.execute(
        "update calendar_connections set pending_account_id = null "
        "where id = 1 and pending_account_id = $1",
        p["account_id"],
    )


async def _write_calendar_pending_cleared(
    conn: asyncpg.Connection, p: dict[str, Any], *, now
) -> None:
    await conn.execute(
        "update calendar_connections set pending_account_id = null "
        "where id = 1 and pending_account_id = $1",
        p["account_id"],
    )


async def _write_calendar_removed(conn: asyncpg.Connection, p: dict[str, Any], *, now) -> None:
    """ADR 0023 decision 4: the local row goes whatever the remote calls do."""
    await conn.execute("delete from calendar_connections where id = 1")


async def _write_calendar_busy_set(conn: asyncpg.Connection, p: dict[str, Any], *, now) -> None:
    """Slot-picker C2. The calendars counted as busy, for the account that is
    connected now; a choice made for an account since replaced is dropped.
    An empty or primary-only choice is stored as null, the default."""
    ids = [str(i) for i in p.get("calendar_ids") or []]
    value = None if not ids or ids == ["primary"] else ids
    await conn.execute(
        "update calendar_connections set busy_calendars = $1 "
        "where id = 1 and connected_account_id = $2",
        value,
        p["account_id"],
    )


async def next_session_timer(conn: asyncpg.Connection, course_id: int) -> asyncpg.Record | None:
    """The course's next pending check-in timer, for /status and resume."""
    return await conn.fetchrow(
        """
        select id, due_at, payload from timers
        where status = $1 and kind = 'session' and (payload ->> 'course_id')::bigint = $2
          and payload ->> 'purpose' in ('checkin', 'reminder')
        order by due_at
        limit 1
        """,
        TimerStatus.PENDING.value,
        course_id,
    )


async def checkin_dates(conn: asyncpg.Connection, course_id: int) -> list[datetime]:
    """When each session's check-in was first delivered, for the weekly quota."""
    rows = await conn.fetch(
        "select first_delivered_at from learning_sessions where course_id = $1", course_id
    )
    return [row["first_delivered_at"] for row in rows]


# ---------------------------------------------------------- Phase 3 writes

_COURSE_STATE_COLUMNS = (
    "status",
    "paused_at",
    "paused_reason",
    "run_ceiling_usd",
    "end_requested_at",
    "ended_at",
    "spend_paused_seconds",
    # Phase 4.
    "pending_request",
    "next_weekly_at",
    "review_cap",
)


async def _write_save_course_state(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """Only the columns named in the payload change; the planner's are never
    touched after approval."""
    columns = [name for name in _COURSE_STATE_COLUMNS if name in payload["state"]]
    if not columns:
        return
    values = []
    for name in columns:
        value = payload["state"][name]
        if name == "run_ceiling_usd" and value is not None:
            value = Decimal(str(value))
        if name in {"paused_at", "end_requested_at", "ended_at", "next_weekly_at"} and isinstance(
            value, str
        ):
            value = datetime.fromisoformat(value)
        values.append(value)
    assignments = ", ".join(f"{name} = ${index + 2}" for index, name in enumerate(columns))
    await conn.execute(
        f"update courses set {assignments}, updated_at = ${len(columns) + 2} where id = $1",
        payload["course_id"],
        *values,
        now,
    )


def _jsonable_date(value: Any) -> date | None:
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _jsonable_instant(value: Any) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


async def _write_open_learning_session(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """Keyed on (course, index), so a step that runs twice opens one session."""
    await conn.execute(
        """
        insert into learning_sessions (
            course_id, session_index, topic_position, status, step, planned_date,
            first_delivered_at, slot_source, data, created_at, updated_at
        )
        values ($1, $2, $3, 'open', 'checkin', $4, $5, $6, $7, $8, $8)
        on conflict (course_id, session_index) do nothing
        """,
        payload["course_id"],
        payload["session_index"],
        payload["topic_position"],
        _jsonable_date(payload["planned_date"]),
        _jsonable_instant(payload["first_delivered_at"]),
        payload.get("slot_source"),
        payload.get("data") or {},
        now,
    )


async def _write_save_learning_session(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await conn.execute(
        """
        update learning_sessions
        set status = $3, step = $4, started_at = $5, closed_at = $6, missed = $7,
            step_attempts = $8, last_error = $9, data = $10, updated_at = $11,
            last_progress_at = coalesce($12, last_progress_at)
        where course_id = $1 and session_index = $2
        """,
        payload["course_id"],
        payload["session_index"],
        payload["status"],
        payload["step"],
        _jsonable_instant(payload.get("started_at")),
        _jsonable_instant(payload.get("closed_at")),
        payload.get("missed"),
        payload.get("step_attempts", 0),
        payload.get("last_error"),
        payload.get("data") or {},
        now,
        _jsonable_instant(payload.get("last_progress_at")),
    )


async def _write_save_questions(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """Keyed on (session, position): a retried question-writing step writes
    the same rows once, which SE-AC-5 asserts."""
    for question in payload["questions"]:
        await conn.execute(
            """
            insert into quiz_questions (
                session_id, position, topic_position, format, is_review, prompt, options,
                answer_key, rubric, reference, grounded, created_at, source_item_id
            )
            values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
            on conflict (session_id, position) do nothing
            """,
            payload["session_id"],
            question["position"],
            question["topic_position"],
            question["format"],
            question.get("is_review", False),
            question["prompt"],
            question.get("options"),
            question["answer_key"],
            question.get("rubric") or [],
            question.get("reference") or "",
            question.get("grounded", False),
            now,
            question.get("source_item_id"),
        )


async def _write_mark_question_asked(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await conn.execute(
        "update quiz_questions set asked_at = coalesce(asked_at, $2) where id = $1",
        payload["question_id"],
        now,
    )


async def _write_save_answer(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """One answer per question. A second write before grading replaces the
    text, which is how texts joined across a batch land (SE-AC-13)."""
    await conn.execute(
        """
        insert into quiz_answers (question_id, answer, inbound_at, messages_joined, created_at)
        values ($1, $2, $3, $4, $5)
        on conflict (question_id) do update
        set answer = excluded.answer, messages_joined = excluded.messages_joined
        where quiz_answers.band is null
        """,
        payload["question_id"],
        payload["answer"],
        _jsonable_instant(payload["inbound_at"]),
        payload.get("messages_joined", 1),
        now,
    )


async def _write_save_grade(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """QE-AC-6. A band lands only with the grade the grader produced, once."""
    await conn.execute(
        """
        update quiz_answers
        set band = $2, score = $3, feedback = $4, graded_via = $5, graded_at = $6,
            grading_attempts = $7, study_day = $8, study_week = $9
        where question_id = $1 and band is null
        """,
        payload["question_id"],
        payload["band"],
        Decimal(str(payload["score"])),
        payload.get("feedback"),
        payload["graded_via"],
        now,
        payload.get("grading_attempts", 0),
        payload.get("study_day"),
        payload.get("study_week"),
    )


async def _write_dispute_grade(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await conn.execute(
        "update quiz_answers set disputed_at = coalesce(disputed_at, $2) where id = $1",
        payload["answer_id"],
        now,
    )


async def _write_save_review_state(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await conn.execute(
        """
        insert into review_state (
            course_id, topic_position, box, due_date, last_band, updated_at, last_format
        )
        values ($1, $2, $3, $4, $5, $6, $7)
        on conflict (course_id, topic_position) do update
        set box = excluded.box, due_date = excluded.due_date,
            last_band = excluded.last_band, updated_at = excluded.updated_at,
            last_format = coalesce(excluded.last_format, review_state.last_format)
        """,
        payload["course_id"],
        payload["topic_position"],
        payload["box"],
        _jsonable_date(payload.get("due_date")),
        payload.get("last_band"),
        now,
        payload.get("last_format"),
    )


async def _write_save_fact(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """ADR 0013 decision 1. The record first; mem0 is synced from it later.

    A fact drawn from an answer is keyed on that answer, so a retried grading
    step writes it once.
    """
    await conn.execute(
        """
        insert into learner_facts (
            course_id, topic_position, kind, fact, source_answer_id, next_sync_at, created_at
        )
        values ($1, $2, $3, $4, $5, $6, $6)
        on conflict (source_answer_id) do nothing
        """,
        payload.get("course_id"),
        payload.get("topic_position"),
        payload["kind"],
        payload["fact"],
        payload.get("source_answer_id"),
        now,
    )


async def _write_mark_fact_synced(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await conn.execute(
        "update learner_facts set mem0_id = $2, synced_at = $3 where id = $1",
        payload["fact_id"],
        payload["mem0_id"],
        now,
    )


async def _write_mark_fact_sync_failed(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await conn.execute(
        """
        update learner_facts
        set sync_attempts = sync_attempts + 1, next_sync_at = $2
        where id = $1
        """,
        payload["fact_id"],
        _jsonable_instant(payload["next_sync_at"]),
    )


async def _write_forget_fact(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await conn.execute(
        "update learner_facts set forgotten_at = coalesce(forgotten_at, $2) where id = $1",
        payload["fact_id"],
        now,
    )


async def _write_mark_fact_deleted(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await conn.execute(
        "update learner_facts set mem0_deleted_at = $2 where id = $1", payload["fact_id"], now
    )


async def _write_save_calendar_request(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """SP-AC-5. The one reconnect message is remembered on the connection."""
    await conn.execute(
        "update calendar_connections set reconnect_requested_at = $1 where id = 1", now
    )


# ================================================================ Phase 4
# Nudges (ADR 0018), the weekly re-plan (ADR 0019) and the material verifier
# (ADR 0020). Reads first, then the writes, each applied in the run
# transaction like every other DomainWrite.


async def stall_nudges(
    conn: asyncpg.Connection, course_id: int, session_index: int, stall_key: str
) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        select * from nudges
        where course_id = $1 and session_index = $2 and stall_key = $3
        order by level
        """,
        course_id,
        session_index,
        stall_key,
    )


async def pending_reminder(conn: asyncpg.Connection, course_id: int) -> asyncpg.Record | None:
    """A pending /later snooze for the course, which suppresses nudges."""
    return await conn.fetchrow(
        """
        select id, due_at from timers
        where status = 'pending' and kind = 'session'
          and (payload ->> 'course_id')::bigint = $1 and payload ->> 'purpose' = 'reminder'
        order by due_at limit 1
        """,
        course_id,
    )


async def next_nudge_timer(conn: asyncpg.Connection, course_id: int) -> asyncpg.Record | None:
    """The course's next pending nudge or pause timer, for /status."""
    return await conn.fetchrow(
        """
        select due_at, payload from timers
        where status = 'pending' and kind = 'nudge' and (payload ->> 'course_id')::bigint = $1
        order by due_at limit 1
        """,
        course_id,
    )


async def course_read_list(conn: asyncpg.Connection, course_id: int) -> list[asyncpg.Record]:
    """The read list as /verify numbers it: accepted items, by topic then id."""
    return await conn.fetch(
        """
        select r.*, t.position as topic_position
        from read_list_items r
        join topics t on t.id = r.topic_id
        where r.course_id = $1 and r.decision = 'accepted'
        order by t.position, r.id
        """,
        course_id,
    )


async def course_canonical_urls(conn: asyncpg.Connection, course_id: int) -> set[str]:
    rows = await conn.fetch(
        """
        select r.url_canonical from read_list_items r
        join courses c on c.session_id = r.session_id
        where c.id = $1
        """,
        course_id,
    )
    return {row["url_canonical"] for row in rows}


async def course_domain_counts(conn: asyncpg.Connection, course_id: int) -> dict[str, int]:
    rows = await conn.fetch(
        """
        select r.domain, count(*) as n from read_list_items r
        join courses c on c.session_id = r.session_id
        where c.id = $1 and r.decision = 'accepted'
        group by r.domain
        """,
        course_id,
    )
    return {row["domain"]: row["n"] for row in rows}


async def pending_proposal(conn: asyncpg.Connection, course_id: int) -> asyncpg.Record | None:
    return await conn.fetchrow(
        "select * from replan_proposals where course_id = $1 and status = 'pending'", course_id
    )


async def proposal_by_id(conn: asyncpg.Connection, proposal_id: int) -> asyncpg.Record | None:
    return await conn.fetchrow("select * from replan_proposals where id = $1", proposal_id)


async def course_proposals(conn: asyncpg.Connection, course_id: int) -> list[asyncpg.Record]:
    return await conn.fetch(
        "select * from replan_proposals where course_id = $1 order by id", course_id
    )


async def graded_answers(conn: asyncpg.Connection, course_id: int) -> list[asyncpg.Record]:
    """Every graded answer with when it was graded, for the weekly summary."""
    return await conn.fetch(
        """
        select s.session_index, q.topic_position, q.is_review, a.score, a.band, a.graded_at
        from quiz_answers a
        join quiz_questions q on q.id = a.question_id
        join learning_sessions s on s.id = q.session_id
        where s.course_id = $1 and a.band is not null
        order by a.graded_at, a.id
        """,
        course_id,
    )


async def _write_save_nudge(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """Keyed on (course, session, stall, level): a retried run writes once."""
    await conn.execute(
        """
        insert into nudges (
            course_id, session_index, stall_key, policy_id, level, anchor_kind, anchor_day,
            due_at, sent_at, dropped_reason, model_line_used, created_at
        )
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
        on conflict (course_id, session_index, stall_key, level) do nothing
        """,
        payload["course_id"],
        payload["session_index"],
        payload["stall_key"],
        payload["policy_id"],
        payload["level"],
        payload["anchor_kind"],
        _jsonable_date(payload["anchor_day"]),
        _jsonable_instant(payload["due_at"]),
        _jsonable_instant(payload.get("sent_at")),
        payload.get("dropped_reason"),
        payload.get("model_line_used", False),
        now,
    )


async def _write_save_replan_proposal(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """ADR 0019 decision 5. A new proposal replaces a pending one."""
    await conn.execute(
        """
        update replan_proposals set status = 'replaced', status_reason = 'replaced',
            decided_at = $2
        where course_id = $1 and status = 'pending' and id <> $3
        """,
        payload["course_id"],
        now,
        payload["id"],
    )
    await conn.execute(
        """
        insert into replan_proposals (id, course_id, trigger, status, payload, created_at)
        values ($1, $2, $3, 'pending', $4, $5)
        on conflict (id) do nothing
        """,
        payload["id"],
        payload["course_id"],
        payload["trigger"],
        payload["payload"],
        _jsonable_instant(payload.get("created_at")) or now,
    )


async def _write_set_replan_status(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """Only a pending proposal changes status, so a reminder or a lapse that
    arrives after an approval does nothing (WR-AC-16)."""
    if payload.get("reminded"):
        await conn.execute(
            "update replan_proposals set reminded_at = $2 where id = $1 and status = 'pending'",
            payload["proposal_id"],
            now,
        )
        return
    await conn.execute(
        """
        update replan_proposals set status = $2, status_reason = $3, decided_at = $4
        where id = $1 and status = 'pending'
        """,
        payload["proposal_id"],
        payload["status"],
        payload.get("reason"),
        now,
    )


async def _write_lapse_replan_proposals(conn, payload: dict[str, Any], *, now: datetime) -> None:
    await conn.execute(
        """
        update replan_proposals set status = 'lapsed', status_reason = $2, decided_at = $3
        where course_id = $1 and status = 'pending'
        """,
        payload["course_id"],
        payload.get("reason", "paused"),
        now,
    )


async def _next_syllabus_version(conn, *, session_id: int, content: Any, now: datetime) -> int:
    """A new approved syllabus version, superseding the approved one before it
    (ADR 0019 decision 7). Planner supersession flips only presented rows, so
    this is its own op."""
    version = await conn.fetchval(
        "select coalesce(max(version), 0) + 1 from syllabus_versions where session_id = $1",
        session_id,
    )
    await conn.execute(
        """
        update syllabus_versions set status = 'superseded', superseded_at = $2
        where session_id = $1 and status = 'approved'
        """,
        session_id,
        now,
    )
    await conn.execute(
        """
        insert into syllabus_versions (session_id, version, status, content, presented_at,
            created_at)
        values ($1, $2, 'approved', $3, $4, $4)
        """,
        session_id,
        version,
        content,
        now,
    )
    return version


async def _write_save_approved_syllabus_version(
    conn, payload: dict[str, Any], *, now: datetime
) -> None:
    version = await _next_syllabus_version(
        conn, session_id=payload["session_id"], content=payload["content"], now=now
    )
    await conn.execute(
        "update courses set syllabus_version = $2, updated_at = $3 where id = $1",
        payload["course_id"],
        version,
        now,
    )


async def _write_apply_replan(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """ADR 0019 decision 7, in one commit. Applies only a proposal that is
    still pending, so an approval racing a lapse or a replacement applies it
    once or not at all, and never the replacement (WR-AC-16)."""
    claimed = await conn.fetchval(
        """
        update replan_proposals set status = 'approved', status_reason = $2, decided_at = $3
        where id = $1 and status = 'pending'
        returning id
        """,
        payload["proposal_id"],
        payload.get("via", "command"),
        now,
    )
    if claimed is None:
        return
    for topic in payload["topics"]:
        await conn.execute(
            "update topics set scheduled_day = $3 where course_id = $1 and position = $2",
            payload["course_id"],
            topic["position"],
            topic["scheduled_day"],
        )
    version = await _next_syllabus_version(
        conn, session_id=payload["session_id"], content=payload["content"], now=now
    )
    await conn.execute(
        """
        update courses
        set estimated_days = $2, estimated_end_date = $3, syllabus_version = $4,
            review_cap = $5, updated_at = $6
        where id = $1
        """,
        payload["course_id"],
        payload["estimated_days"],
        _jsonable_date(payload["estimated_end_date"]),
        version,
        payload["review_cap"],
        now,
    )
    for position in payload.get("reinforce", []):
        await conn.execute(
            """
            insert into review_state (course_id, topic_position, box, due_date, updated_at)
            values ($1, $2, 1, $3, $4)
            on conflict (course_id, topic_position) do update
            set box = 1, due_date = excluded.due_date, updated_at = excluded.updated_at
            """,
            payload["course_id"],
            position,
            _jsonable_date(payload["review_due"]),
            now,
        )
    await conn.execute(
        "update replan_proposals set applied_version = $2 where id = $1",
        payload["proposal_id"],
        version,
    )


async def _write_save_verdict(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """ADR 0020 decisions 4 and 5. ``decision`` keeps its ingest meaning; a
    skip sets the separate flag, which ``topic_reading`` honours."""
    await conn.execute(
        """
        update read_list_items
        set verdict = $2, verdict_justification = $3, core_ideas = $4, verdict_model = $5,
            verified_at = $6, not_recommended = $7
        where id = $1
        """,
        payload["item_id"],
        payload["verdict"],
        payload["justification"],
        payload["core_ideas"],
        payload.get("model"),
        now,
        payload["verdict"] == "skip",
    )


async def _write_add_alternative(conn, payload: dict[str, Any], *, now: datetime) -> None:
    """ADR 0020 decision 7. A confirmed alternative, with its course and topic
    set so lessons find it. Keyed on (session, url), so a retry writes once."""
    await conn.execute(
        """
        insert into read_list_items (
            session_id, course_id, topic_id, topic_index, url, url_canonical, domain, title,
            extract, extract_truncated, score, score_relative, decision, reason, judge,
            retrieved_at, created_at, provider
        )
        values (
            $1, $2, (select id from topics where course_id = $2 and position = $3), $3, $4, $5,
            $6, $7, $8, $9, $10, $11, 'accepted', 'verifier_alternative', $12, $13, $13, $14
        )
        on conflict (session_id, url_canonical) do nothing
        """,
        payload["session_id"],
        payload["course_id"],
        payload["topic_position"],
        payload["url"],
        payload["url_canonical"],
        payload["domain"],
        payload.get("title"),
        payload.get("extract"),
        payload.get("extract_truncated", False),
        payload.get("score"),
        payload.get("score_relative"),
        payload.get("judge", "score"),
        now,
        # ADR 0024 decision 8: a pending request saved before Phase 5 reads exa.
        payload.get("provider", "exa"),
    )


async def _write_save_transcript(conn: asyncpg.Connection, p: dict[str, Any], *, now) -> None:
    """ADR 0021 decision 7. The transcript, never the audio."""
    await conn.execute(
        """
        update events
        set transcript = $2, transcript_confidence = $3, transcript_vendor = $4
        where id = $1
        """,
        int(p["event_id"]),
        p["transcript"],
        float(p["confidence"]),
        p["vendor"],
    )


# ================================================================ Phase 5
# The settings record and the dashboard link (ADR 0022).


async def load_settings_row(conn: asyncpg.Connection) -> asyncpg.Record | None:
    return await conn.fetchrow("select * from settings where id = 1")


async def seed_settings_row(conn: asyncpg.Connection, schedule: Any, *, now: datetime):
    """Decision 1: a missing row is inserted from the environment, the seed.
    Concurrent seeders agree, so a conflict keeps whichever landed first."""
    await conn.execute(
        """
        insert into settings (
            id, timezone, quiet_hours_start, quiet_hours_end,
            checkin_window_start, checkin_window_end, checkin_fixed_slot, updated_at
        ) values (1, $1, $2, $3, $4, $5, $6, $7)
        on conflict (id) do nothing
        """,
        schedule.timezone,
        schedule.quiet_hours_start,
        schedule.quiet_hours_end,
        schedule.checkin_window_start,
        schedule.checkin_window_end,
        schedule.checkin_fixed_slot,
        now,
    )
    return await load_settings_row(conn)


def _clock_time(value: str):
    from datetime import time as _time

    hours, minutes = value.split(":")[:2]
    return _time(int(hours), int(minutes))


async def _write_save_settings(conn: asyncpg.Connection, p: dict[str, Any], *, now) -> None:
    """Decision 4. The row and its audit entry, in the run's transaction."""
    from datetime import date as _date

    row = p["row"]
    pending_from = row.get("pending_timezone_from")
    version = await conn.fetchval(
        """
        update settings set
            timezone = $1, pending_timezone = $2, pending_timezone_from = $3,
            quiet_hours_start = $4, quiet_hours_end = $5,
            checkin_window_start = $6, checkin_window_end = $7, checkin_fixed_slot = $8,
            version = version + 1, updated_at = $9
        where id = 1
        returning version
        """,
        row["timezone"],
        row.get("pending_timezone"),
        _date.fromisoformat(pending_from) if pending_from else None,
        _clock_time(row["quiet_hours_start"]),
        _clock_time(row["quiet_hours_end"]),
        _clock_time(row["checkin_window_start"]),
        _clock_time(row["checkin_window_end"]),
        _clock_time(row["checkin_fixed_slot"]),
        now,
    )
    await conn.execute(
        """
        insert into settings_changes (version, source, old_values, new_values, created_at)
        values ($1, $2, $3, $4, $5)
        """,
        version,
        p["source"],
        p["old"],
        p["new"],
        now,
    )


async def _write_recompute_held(conn: asyncpg.Connection, p: dict[str, Any], *, now) -> None:
    """Decision 4 and DA-AC-8. Messages held for quiet hours and still unsent
    follow the new window: out of it now, or paced from its new end."""
    from zoneinfo import ZoneInfo

    from wiser.quiet_hours import QuietHours

    quiet = QuietHours(
        start=_clock_time(p["start"]),
        end=_clock_time(p["end"]),
        timezone=ZoneInfo(p["timezone"]),
    )
    rows = await conn.fetch(
        """
        select id from outbox
        where status = $1 and send_after > $2
        order by send_after, id
        for update
        """,
        OutboxStatus.QUEUED.value,
        now,
    )
    rate = int(p["release_rate_seconds"])
    for index, row in enumerate(rows):
        await conn.execute(
            "update outbox set send_after = $2 where id = $1",
            row["id"],
            quiet.release_time(now, index, rate),
        )


async def _write_repick_timer(conn: asyncpg.Connection, p: dict[str, Any], *, now) -> None:
    """DA-AC-9. The old check-in is cancelled only if it is still pending,
    and the new one is set only if the old one was. A timer the scheduler
    has already fired is left alone, so a change racing a due check-in
    yields exactly one check-in."""
    cancelled = await conn.fetchval(
        """
        update timers set status = $2
        where id = $1 and status = $3
        returning id
        """,
        int(p["timer_id"]),
        TimerStatus.CANCELLED.value,
        TimerStatus.PENDING.value,
    )
    if cancelled is None:
        return
    await insert_timer(
        conn,
        kind=p["kind"],
        due_at=datetime.fromisoformat(p["due_at"]),
        payload=p["payload"],
        now=now,
    )


async def _write_save_link_code(conn: asyncpg.Connection, p: dict[str, Any], *, now) -> None:
    """Decision 8. Only the hash is stored; a new code replaces the last."""
    await conn.execute(
        """
        insert into telegram_link (id, code_hash, code_expires_at, code_requested_at, attempts)
        values (1, $1, $2, $3, 0)
        on conflict (id) do update set
            code_hash = excluded.code_hash,
            code_expires_at = excluded.code_expires_at,
            code_requested_at = excluded.code_requested_at,
            attempts = 0
        """,
        p["code_hash"],
        datetime.fromisoformat(p["expires_at"]),
        now,
    )


async def telegram_link(conn: asyncpg.Connection) -> asyncpg.Record | None:
    return await conn.fetchrow("select * from telegram_link where id = 1")


_DOMAIN_WRITERS = {
    DomainOp.SAVE_SESSION: _write_save_session,
    DomainOp.SAVE_SYLLABUS_VERSION: _write_save_syllabus_version,
    DomainOp.SUPERSEDE_SYLLABUS_VERSIONS: _write_supersede_syllabus_versions,
    DomainOp.SAVE_READ_LIST_ITEM: _write_save_read_list_item,
    DomainOp.CREATE_COURSE: _write_create_course,
    DomainOp.ENQUEUE_CONTINUATION: _write_enqueue_continuation,
    DomainOp.CANCEL_TIMERS: _write_cancel_timers,
    DomainOp.SAVE_COURSE_STATE: _write_save_course_state,
    DomainOp.OPEN_LEARNING_SESSION: _write_open_learning_session,
    DomainOp.SAVE_LEARNING_SESSION: _write_save_learning_session,
    DomainOp.SAVE_QUESTIONS: _write_save_questions,
    DomainOp.MARK_QUESTION_ASKED: _write_mark_question_asked,
    DomainOp.SAVE_ANSWER: _write_save_answer,
    DomainOp.SAVE_GRADE: _write_save_grade,
    DomainOp.DISPUTE_GRADE: _write_dispute_grade,
    DomainOp.SAVE_REVIEW_STATE: _write_save_review_state,
    DomainOp.SAVE_FACT: _write_save_fact,
    DomainOp.MARK_FACT_SYNCED: _write_mark_fact_synced,
    DomainOp.MARK_FACT_SYNC_FAILED: _write_mark_fact_sync_failed,
    DomainOp.FORGET_FACT: _write_forget_fact,
    DomainOp.MARK_FACT_DELETED: _write_mark_fact_deleted,
    DomainOp.SAVE_CALENDAR_REQUEST: _write_save_calendar_request,
    DomainOp.SAVE_NUDGE: _write_save_nudge,
    DomainOp.SAVE_REPLAN_PROPOSAL: _write_save_replan_proposal,
    DomainOp.SET_REPLAN_STATUS: _write_set_replan_status,
    DomainOp.LAPSE_REPLAN_PROPOSALS: _write_lapse_replan_proposals,
    DomainOp.APPLY_REPLAN: _write_apply_replan,
    DomainOp.SAVE_VERDICT: _write_save_verdict,
    DomainOp.ADD_ALTERNATIVE: _write_add_alternative,
    DomainOp.SAVE_APPROVED_SYLLABUS_VERSION: _write_save_approved_syllabus_version,
    DomainOp.SAVE_TRANSCRIPT: _write_save_transcript,
    DomainOp.SAVE_SETTINGS: _write_save_settings,
    DomainOp.RECOMPUTE_HELD: _write_recompute_held,
    DomainOp.REPICK_TIMER: _write_repick_timer,
    DomainOp.SAVE_LINK_CODE: _write_save_link_code,
    DomainOp.CALENDAR_PENDING: _write_calendar_pending,
    DomainOp.CALENDAR_CONNECTED: _write_calendar_connected,
    DomainOp.CALENDAR_PENDING_CLEARED: _write_calendar_pending_cleared,
    DomainOp.CALENDAR_REMOVED: _write_calendar_removed,
    DomainOp.CALENDAR_BUSY_SET: _write_calendar_busy_set,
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
    "learning_sessions",
    "quiz_questions",
    "quiz_answers",
    "review_state",
    "learner_facts",
    "calendar_connections",
    "nudges",
    "replan_proposals",
    "settings",
    "settings_changes",
    "telegram_link",
    "search_calls",
)
