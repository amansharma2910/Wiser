"""Event backbone schema.

ADR 0001 fixes four backbone tables: events, timers, outbox and runs. A fifth
table, system_state, holds operational cursors that have nowhere else to live:
the polling offset and the scheduler heartbeat. The polling offset in
particular cannot be derived from ``max(update_id)``, because an update from a
non-allowlisted sender is rejected before it reaches events (AC-5) and would
otherwise be refetched forever. This deviation is recorded in the feature doc.

The runs table carries model, tokens_in, tokens_out and cost_usd from this
first migration. They are null throughout Phase 1 by design, per the tracking
plan's unit economics section.

Revision ID: 0001
Revises:
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table events (
            id              bigserial primary key,
            source          text        not null check (source in ('telegram', 'timer')),
            kind            text        not null,
            update_id       bigint,
            timer_id        bigint,
            chat_id         bigint,
            sender_id       bigint,
            text            text,
            voice_file_id   text,
            payload         jsonb       not null default '{}'::jsonb,
            status          text        not null default 'pending'
                                        check (status in ('pending', 'claimed', 'done', 'dead')),
            attempts        integer     not null default 0,
            claimed_by      uuid,
            lease_expires_at timestamptz,
            correlation_id  text,
            created_at      timestamptz not null default now(),
            processed_at    timestamptz
        )
        """
    )
    # M3. The deduplication guarantee. Partial, because timer events carry no
    # update_id and must not collide with one another.
    op.execute(
        "create unique index events_update_id_key on events (update_id) where update_id is not null"
    )
    op.execute("create index events_claimable_idx on events (status, id)")
    op.execute("create index events_pending_created_idx on events (status, created_at)")
    op.execute(
        "create index events_lease_idx on events (status, lease_expires_at) "
        "where lease_expires_at is not null"
    )

    op.execute(
        """
        create table timers (
            id              bigserial primary key,
            kind            text        not null,
            payload         jsonb       not null default '{}'::jsonb,
            due_at          timestamptz not null,
            status          text        not null default 'pending'
                                        check (status in ('pending', 'fired', 'cancelled')),
            fired_at        timestamptz,
            correlation_id  text,
            created_at      timestamptz not null default now()
        )
        """
    )
    op.execute("create index timers_due_idx on timers (status, due_at)")

    op.execute(
        """
        create table outbox (
            id                   bigserial primary key,
            idempotency_key      text        not null unique,
            target               text        not null,
            body                 text        not null,
            reason               text        not null default 'reply',
            status               text        not null default 'queued'
                                             check (status in
                                                 ('queued', 'sending', 'sent', 'dead')),
            attempts             integer     not null default 0,
            send_after           timestamptz not null default now(),
            held_for_quiet_hours boolean     not null default false,
            sending_since        timestamptz,
            provider_message_id  text,
            last_error           text,
            run_id               uuid,
            correlation_id       text,
            created_at           timestamptz not null default now(),
            sent_at              timestamptz,
            dead_at              timestamptz
        )
        """
    )
    op.execute("create index outbox_ready_idx on outbox (status, send_after)")
    op.execute(
        "create index outbox_sending_idx on outbox (status, sending_since) "
        "where sending_since is not null"
    )
    # A send that lands is recorded once. A provider message ID arriving twice
    # is the duplicate signal the tracking plan calls duplicate_delivery_detected.
    op.execute(
        "create unique index outbox_provider_message_id_key on outbox (provider_message_id) "
        "where provider_message_id is not null"
    )

    op.execute(
        """
        create table runs (
            id               uuid primary key,
            trigger          text        not null,
            batch_size       integer     not null default 0,
            status           text        not null default 'running'
                                         check (status in ('running', 'completed', 'failed')),
            started_at       timestamptz not null default now(),
            finished_at      timestamptz,
            duration_ms      integer,
            events_processed integer     not null default 0,
            messages_queued  integer     not null default 0,
            timers_set       integer     not null default 0,
            error_class      text,
            correlation_id   text,
            model            text,
            tokens_in        integer,
            tokens_out       integer,
            cost_usd         numeric(12, 6)
        )
        """
    )
    op.execute("create index runs_started_idx on runs (started_at desc)")
    op.execute("create index runs_status_idx on runs (status, finished_at desc)")

    op.execute(
        """
        create table system_state (
            key        text primary key,
            value      jsonb       not null,
            updated_at timestamptz not null default now()
        )
        """
    )


def downgrade() -> None:
    op.execute("drop table if exists system_state")
    op.execute("drop table if exists runs")
    op.execute("drop table if exists outbox")
    op.execute("drop table if exists timers")
    op.execute("drop table if exists events")
