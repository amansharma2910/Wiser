"""Phase 5 schema: voice answers, the dashboard and the search fallback.

ADRs 0021 to 0024. One migration for the three features, as 0004 and 0005
were for Phases 3 and 4.

Changes to earlier tables:

* ``events`` gains the transcript of a voice message, its confidence, the
  vendor and the duration (ADR 0021 decision 7). Audio is never stored.
* ``read_list_items`` gains ``provider``, backfilled to ``exa`` for every
  existing row (ADR 0024 decision 8).
* ``calendar_connections`` moves from an encrypted Google refresh token to a
  Composio connection reference (ADR 0023 decision 5). The token column is
  dropped. An existing row keeps its place with no connected account, which
  the slot picker reads as a broken connection: the fixed slot is used and
  the learner is asked once to reconnect from the dashboard.

New tables: ``settings``, the singleton settings record seeded here from the
environment (ADR 0022 decision 1); ``settings_changes``, its audit trail; and
``telegram_link``, the singleton dashboard-to-Telegram link (decision 8).

The downgrade restores the Phase 4 schema. It cannot restore a dropped
token, so it deletes any calendar connection; the learner reconnects.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def _seed_values() -> dict[str, str]:
    # The environment is the seed and nothing more (ADR 0022 decision 1).
    # Imported here so the migration module itself stays importable without a
    # configured environment.
    from wiser.config import get_settings

    settings = get_settings()
    return {
        "timezone": settings.timezone,
        "quiet_hours_start": settings.quiet_hours_start.isoformat(),
        "quiet_hours_end": settings.quiet_hours_end.isoformat(),
        "checkin_window_start": settings.checkin_window_start.isoformat(),
        "checkin_window_end": settings.checkin_window_end.isoformat(),
        "checkin_fixed_slot": settings.checkin_fixed_slot.isoformat(),
    }


def upgrade() -> None:
    op.execute(
        """
        alter table events
            add column transcript            text,
            add column transcript_confidence double precision,
            add column transcript_vendor     text,
            add column voice_duration_secs   integer
        """
    )
    op.execute(
        """
        alter table read_list_items
            add column provider text not null default 'exa'
                check (provider in ('exa', 'octen'))
        """
    )
    # ------------------------------------------------ calendar connection
    # ADR 0023 decision 5. The token goes; a row that had one keeps its place
    # with no connected account, which the slot picker reads as a broken
    # connection: fixed slot, and one message asking to reconnect.
    op.execute(
        """
        alter table calendar_connections
            drop column token_ciphertext,
            alter column scope drop not null,
            alter column connected_at drop not null,
            alter column provider set default 'composio',
            add column connected_account_id text,
            add column pending_account_id   text,
            add column composio_user_id     text
        """
    )
    op.execute(
        "update calendar_connections set provider = 'composio', scope = null, "
        "reconnect_requested_at = null"
    )

    # ---------------------------------------------------------- settings
    op.execute(
        """
        create table settings (
            id                     smallint    primary key default 1 check (id = 1),
            timezone               text        not null,
            pending_timezone       text,
            pending_timezone_from  date,
            quiet_hours_start      time        not null,
            quiet_hours_end        time        not null,
            checkin_window_start   time        not null,
            checkin_window_end     time        not null,
            checkin_fixed_slot     time        not null,
            version                integer     not null default 1,
            updated_at             timestamptz not null default now()
        )
        """
    )
    seed = _seed_values()
    op.execute(
        sa.text(
            """
            insert into settings (
                timezone, quiet_hours_start, quiet_hours_end,
                checkin_window_start, checkin_window_end, checkin_fixed_slot
            ) values (
                :timezone, cast(:quiet_hours_start as time), cast(:quiet_hours_end as time),
                cast(:checkin_window_start as time), cast(:checkin_window_end as time),
                cast(:checkin_fixed_slot as time)
            )
            """
        ).bindparams(**seed)
    )
    op.execute(
        """
        create table settings_changes (
            id          bigserial   primary key,
            version     integer     not null,
            source      text        not null check (source in ('dashboard', 'seed', 'fold')),
            old_values  jsonb       not null,
            new_values  jsonb       not null,
            created_at  timestamptz not null
        )
        """
    )

    # ----------------------------------------------------- telegram link
    op.execute(
        """
        create table telegram_link (
            id                smallint    primary key default 1 check (id = 1),
            code_hash         text,
            code_expires_at   timestamptz,
            code_requested_at timestamptz,
            attempts          integer     not null default 0,
            locked_until      timestamptz,
            supabase_sub      text,
            linked_at         timestamptz
        )
        """
    )


def downgrade() -> None:
    op.execute("drop table telegram_link")
    op.execute("drop table settings_changes")
    op.execute("drop table settings")
    op.execute("delete from calendar_connections")
    op.execute(
        """
        alter table calendar_connections
            drop column connected_account_id,
            drop column pending_account_id,
            drop column composio_user_id,
            alter column provider set default 'google',
            alter column connected_at set not null,
            alter column scope set not null,
            add column token_ciphertext bytea not null
        """
    )
    op.execute("alter table read_list_items drop column provider")
    op.execute(
        """
        alter table events
            drop column transcript,
            drop column transcript_confidence,
            drop column transcript_vendor,
            drop column voice_duration_secs
        """
    )
