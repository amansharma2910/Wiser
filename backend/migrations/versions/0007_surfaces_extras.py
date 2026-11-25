"""Phase 5, the Should and Could items built after the Musts.

* ``search_calls``: one row per search provider call, for the per-provider
  counter on the health view (search-fallback S2). Provider, whether it was
  the fallback, the outcome, the hit count and the latency. Never the query.
* ``calendar_connections.busy_calendars``: the calendar ids the learner chose
  to count as busy (slot-picker C2). Null means the primary calendar only,
  which is the default and what a reconnect returns to.

Revision ID: 0007
Revises: 0006
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table search_calls (
            id          bigserial   primary key,
            provider    text        not null,
            fallback    boolean     not null,
            outcome     text        not null
                check (outcome in ('ok', 'empty', 'transient', 'auth')),
            hits        integer     not null default 0,
            latency_ms  integer     not null default 0,
            created_at  timestamptz not null
        )
        """
    )
    op.execute("create index search_calls_created_at on search_calls (created_at)")
    op.execute("alter table calendar_connections add column busy_calendars text[]")


def downgrade() -> None:
    op.execute("alter table calendar_connections drop column busy_calendars")
    op.execute("drop table search_calls")
