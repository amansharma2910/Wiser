"""Phase 3 schema: the learning loop.

Four features share this migration because they share a lifetime: a session
asks questions written by the quiz engine, records facts the memory layer
keeps, and is scheduled by the slot picker. ADR 0011 decision 9 names the new
tables; ADRs 0012 to 0015 add the columns.

Changes to earlier tables, all additive:

* ``courses`` gains what the session engine needs after the planner session
  closes (ADR 0011 decision 8): the chat to message, a pause reason and
  timestamp, the run budget scope and ceiling (ADR 0012), the pending
  end request and end time for ``/endcourse``, and the days paused for spend,
  which extend the effective end date the completion metric reads.
* ``outbox`` gains ``quiet_hours_exempt`` (ADR 0014). A reply queued within
  15 minutes of the learner's own message is sent inside quiet hours and
  flagged, so the sender's post-send assertion can tell it from a violation.

Learner facts live in Postgres as the record and mem0 holds a searchable copy
(ADR 0013). The sync and delete queues are columns on the fact row rather
than separate tables, because a fact has exactly one pending mem0 operation
at a time.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------- earlier tables
    op.execute(
        """
        alter table courses
            add column chat_id              bigint,
            add column paused_at            timestamptz,
            add column paused_reason        text check (paused_reason in ('learner', 'spend')),
            add column run_scope            text unique,
            add column run_ceiling_usd      numeric(12, 6),
            add column end_requested_at     timestamptz,
            add column ended_at             timestamptz,
            add column spend_paused_seconds bigint not null default 0
        """
    )
    op.execute("alter table outbox add column quiet_hours_exempt boolean not null default false")

    # ------------------------------------------------- learning sessions
    # One row per study day's session. Exactly one may be open per course,
    # which is what holds the next check-in (session-engine M7).
    op.execute(
        """
        create table learning_sessions (
            id                 bigserial primary key,
            course_id          bigint      not null references courses (id) on delete cascade,
            session_index      integer     not null check (session_index >= 1),
            topic_position     integer     not null,
            status             text        not null default 'open'
                                           check (status in
                                               ('open', 'completed', 'skipped', 'abandoned')),
            step               text        not null default 'checkin',
            planned_date       date        not null,
            first_delivered_at timestamptz not null,
            started_at         timestamptz,
            closed_at          timestamptz,
            missed             boolean,
            slot_source        text,
            step_attempts      integer     not null default 0,
            last_error         text,
            data               jsonb       not null default '{}'::jsonb,
            created_at         timestamptz not null default now(),
            updated_at         timestamptz not null default now(),
            unique (course_id, session_index)
        )
        """
    )
    op.execute(
        "create unique index learning_sessions_one_open "
        "on learning_sessions (course_id) where status = 'open'"
    )

    # ------------------------------------------------------- questions
    op.execute(
        """
        create table quiz_questions (
            id             bigserial primary key,
            session_id     bigint      not null references learning_sessions (id)
                                       on delete cascade,
            position       integer     not null check (position >= 1),
            topic_position integer     not null,
            format         text        not null
                                       check (format in
                                           ('multiple_choice', 'explain_back', 'applied')),
            is_review      boolean     not null default false,
            prompt         text        not null,
            options        jsonb,
            answer_key     text        not null,
            rubric         jsonb       not null default '[]'::jsonb,
            reference      text        not null default '',
            grounded       boolean     not null default false,
            -- Quiz-engine M4: the read list item a question was written from,
            -- so Phase 4 can drop a skip-band source's questions.
            source_item_id bigint      references read_list_items (id) on delete set null,
            asked_at       timestamptz,
            created_at     timestamptz not null default now(),
            unique (session_id, position)
        )
        """
    )
    op.execute(
        """
        create table quiz_answers (
            id               bigserial primary key,
            question_id      bigint      not null unique references quiz_questions (id)
                                         on delete cascade,
            answer           text        not null,
            inbound_at       timestamptz not null,
            messages_joined  integer     not null default 1,
            band             text        check (band in ('correct', 'partial', 'wrong')),
            score            numeric(3, 2),
            feedback         text,
            graded_via       text        check (graded_via in ('rule', 'model')),
            -- Quiz-engine M7: the weekly trend is a query, never a model output.
            study_day        integer,
            study_week       integer,
            graded_at        timestamptz,
            grading_attempts integer     not null default 0,
            disputed_at      timestamptz,
            created_at       timestamptz not null default now()
        )
        """
    )

    # -------------------------------------------------------- reviews
    # ADR 0006 parameters 28 to 30. Per topic, entering box 1 when the
    # topic's last session completes. A null due date is retired.
    op.execute(
        """
        create table review_state (
            course_id      bigint      not null references courses (id) on delete cascade,
            topic_position integer     not null,
            box            integer     not null check (box between 1 and 4),
            due_date       date,
            last_band      text        check (last_band in ('correct', 'partial', 'wrong')),
            -- Quiz-engine M9: the next review uses a different format.
            last_format    text,
            updated_at     timestamptz not null default now(),
            primary key (course_id, topic_position)
        )
        """
    )

    # --------------------------------------------------- learner facts
    op.execute(
        """
        create table learner_facts (
            id                bigserial primary key,
            course_id         bigint      references courses (id) on delete set null,
            topic_position    integer,
            kind              text        not null
                                          check (kind in
                                              ('misconception', 'worked_explanation',
                                               'preference')),
            fact              text        not null,
            source_answer_id  bigint      unique references quiz_answers (id)
                                          on delete set null,
            mem0_id           text,
            synced_at         timestamptz,
            sync_attempts     integer     not null default 0,
            next_sync_at      timestamptz not null default now(),
            forgotten_at      timestamptz,
            mem0_deleted_at   timestamptz,
            created_at        timestamptz not null default now()
        )
        """
    )
    op.execute(
        "create index learner_facts_unsynced on learner_facts (next_sync_at) "
        "where synced_at is null and forgotten_at is null"
    )

    # ------------------------------------------------ calendar connection
    # ADR 0015. One learner, one connection: the singleton key enforces it.
    op.execute(
        """
        create table calendar_connections (
            id                     smallint    primary key default 1 check (id = 1),
            provider               text        not null default 'google',
            token_ciphertext       bytea       not null,
            scope                  text        not null,
            user_type              text,
            connected_at           timestamptz not null,
            reconnect_requested_at timestamptz
        )
        """
    )


def downgrade() -> None:
    op.execute("drop table calendar_connections")
    op.execute("drop table learner_facts")
    op.execute("drop table review_state")
    op.execute("drop table quiz_answers")
    op.execute("drop table quiz_questions")
    op.execute("drop table learning_sessions")
    op.execute("alter table outbox drop column quiet_hours_exempt")
    op.execute(
        """
        alter table courses
            drop column chat_id,
            drop column paused_at,
            drop column paused_reason,
            drop column run_scope,
            drop column run_ceiling_usd,
            drop column end_requested_at,
            drop column ended_at,
            drop column spend_paused_seconds
        """
    )
