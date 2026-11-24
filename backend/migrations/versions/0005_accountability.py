"""Phase 4 schema: nudges, the weekly re-plan and the material verifier.

ADRs 0017 to 0020. One migration for the three features, as 0004 was for
Phase 3, because they share the courses table and ship together.

Changes to earlier tables, all additive apart from one widened check:

* ``courses.paused_reason`` accepts ``missed`` (ADR 0018 decision 8).
* ``courses`` gains the one pending request (ADR 0017 decision 3), the weekly
  clock (ADR 0019 decision 2), the review cap a re-plan raises (decision 7),
  and the first approval's planned count and end date, written once and never
  changed, so completion against the first approval can still be reported
  after a re-plan (decision 9). Existing courses are backfilled from their
  current values, which are their first values because nothing has ever
  re-planned them.
* ``learning_sessions`` gains ``last_progress_at``, the anchor of the
  no-progress trigger (ADR 0018 decision 2).
* ``read_list_items`` gains the verdict columns and ``not_recommended``
  (ADR 0020 decision 4). ``decision`` keeps its ingest meaning.

New tables: ``nudges``, the log Phase 6 reads (ADR 0018 decision 7), and
``replan_proposals``, with one pending proposal per course enforced by a
partial unique index (ADR 0019 decision 5).

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table courses drop constraint if exists courses_paused_reason_check")
    op.execute(
        """
        alter table courses
            add constraint courses_paused_reason_check
                check (paused_reason in ('learner', 'spend', 'missed')),
            add column pending_request      jsonb,
            add column next_weekly_at       timestamptz,
            add column review_cap           integer check (review_cap > 0),
            add column first_estimated_days integer,
            add column first_end_date       date
        """
    )
    op.execute(
        """
        update courses
        set first_estimated_days = estimated_days, first_end_date = estimated_end_date
        where first_estimated_days is null
        """
    )
    op.execute("alter table learning_sessions add column last_progress_at timestamptz")
    op.execute(
        """
        alter table read_list_items
            add column verdict               text
                check (verdict in ('worth_reading', 'mixed', 'skip')),
            add column verdict_justification text,
            add column core_ideas            jsonb,
            add column verdict_model         text,
            add column verified_at           timestamptz,
            add column not_recommended       boolean not null default false
        """
    )

    # ------------------------------------------------------------ nudges
    # One row per nudge, sent or dropped. A stall is keyed by its session and
    # the anchor it was set against, so a retried run writes the row once.
    op.execute(
        """
        create table nudges (
            id               bigserial primary key,
            course_id        bigint      not null references courses (id) on delete cascade,
            session_index    integer     not null,
            stall_key        text        not null,
            policy_id        text        not null,
            level            integer     not null check (level between 1 and 9),
            anchor_kind      text        not null check (anchor_kind in ('unstarted', 'stalled')),
            anchor_day       date        not null,
            due_at           timestamptz not null,
            sent_at          timestamptz,
            dropped_reason   text,
            model_line_used  boolean     not null default false,
            created_at       timestamptz not null,
            unique (course_id, session_index, stall_key, level)
        )
        """
    )
    op.execute("create index nudges_course on nudges (course_id, session_index)")

    # -------------------------------------------------- re-plan proposals
    op.execute(
        """
        create table replan_proposals (
            id                bigserial primary key,
            course_id         bigint      not null references courses (id) on delete cascade,
            trigger           text        not null check (trigger in ('weekly', 'resume')),
            status            text        not null
                check (status in ('pending', 'approved', 'replaced', 'lapsed', 'discarded')),
            status_reason     text,
            payload           jsonb       not null,
            created_at        timestamptz not null,
            reminded_at       timestamptz,
            decided_at        timestamptz,
            applied_version   integer
        )
        """
    )
    op.execute(
        """
        create unique index replan_proposals_one_pending
        on replan_proposals (course_id) where status = 'pending'
        """
    )


def downgrade() -> None:
    op.execute("drop table replan_proposals")
    op.execute("drop table nudges")
    op.execute(
        """
        alter table read_list_items
            drop column verdict,
            drop column verdict_justification,
            drop column core_ideas,
            drop column verdict_model,
            drop column verified_at,
            drop column not_recommended
        """
    )
    op.execute("alter table learning_sessions drop column last_progress_at")
    op.execute("update courses set paused_reason = 'learner' where paused_reason = 'missed'")
    op.execute("alter table courses drop constraint if exists courses_paused_reason_check")
    op.execute(
        """
        alter table courses
            drop column pending_request,
            drop column next_weekly_at,
            drop column review_cap,
            drop column first_estimated_days,
            drop column first_end_date,
            add constraint courses_paused_reason_check
                check (paused_reason in ('learner', 'spend'))
        """
    )
