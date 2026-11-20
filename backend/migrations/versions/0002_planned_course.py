"""Phase 2 schema: the planned course.

Three features land in one migration because they share a lifetime: a planner
session spends money through the gateway and collects reading through the
researcher, and all three write rows that only make sense together.

Two changes to Phase 1 tables, both required by ADR 0007:

* ``events.source`` gains ``internal``, so a run can write its own
  continuation event into the inbox. Decision 2 calls this out as the one
  genuinely new pattern in the phase.
* ``events.available_at`` gives the event retry path the backoff it has never
  had. ADR 0006 parameter 14 reuses the outbox schedule rather than inventing
  a second one. The column defaults to now(), so every existing row is
  immediately claimable and the backfill is the default itself.

The store split in section 5 of the course planner plan is normative, and the
columns below are that table: anything the system queries or branches on is
here, and the narrative lives in the markdown file.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------- Phase 1 amendments
    op.execute("alter table events drop constraint events_source_check")
    op.execute(
        "alter table events add constraint events_source_check "
        "check (source in ('telegram', 'timer', 'internal'))"
    )
    # ADR 0006 parameter 14. A released event waits out its backoff here
    # instead of being reclaimed by the next one second poll.
    op.execute("alter table events add column available_at timestamptz not null default now()")
    op.execute("create index events_available_idx on events (status, available_at)")

    # ------------------------------------------------------------ courses
    # One live course at a time, per PRD section 1 and CP-AC-14. The index
    # covers paused as well as active: a course paused on the spend ceiling
    # is still the user's course, and permitting a second one while it waits
    # would be the same defect wearing a different status.
    op.execute(
        """
        create table courses (
            id                   bigserial primary key,
            budget_scope         text        not null unique,
            session_id           bigint      not null unique,
            concept              text        not null,
            level                text        not null,
            goal                 text        not null,
            minutes_per_day      integer     not null,
            start_date           date        not null,
            estimated_end_date   date        not null,
            estimated_days       integer     not null,
            status               text        not null default 'active'
                                             check (status in
                                                 ('active', 'paused', 'completed', 'abandoned')),
            over_three_weeks_ack boolean     not null default false,
            oversize_path        text        check (oversize_path in
                                                 ('narrow', 'split', 'proceed')),
            syllabus_version     integer     not null,
            markdown_path        text,
            approved_at          timestamptz,
            created_at           timestamptz not null default now(),
            updated_at           timestamptz not null default now()
        )
        """
    )
    op.execute(
        "create unique index courses_one_live_idx on courses ((true)) "
        "where status in ('active', 'paused')"
    )

    # --------------------------------------------------- planner sessions
    # The step machine's record. ADR 0007 decision 1: this row, not any
    # framework state, is what survives a crash. LangGraph is rebuilt from it
    # at the start of every step and discarded at the end of one.
    #
    # budget_scope is created at the first intake message and copied onto the
    # course row when the course is created, so setup spend stays attributed
    # to the course it produced. The identifier itself never changes, because
    # the ledger is append-only and rewriting history to re-attribute it
    # would be the one thing an append-only ledger must not do.
    op.execute(
        """
        create table planner_sessions (
            id               bigserial primary key,
            budget_scope     text        not null unique,
            chat_id          bigint      not null,
            status           text        not null default 'intake'
                                         check (status in
                                             ('intake', 'planning', 'awaiting_approval',
                                              'paused', 'approved', 'abandoned',
                                              'expired', 'failed')),
            step             text        not null default 'collect_intake',
            step_attempts    integer     not null default 0,
            intake           jsonb       not null default '{}'::jsonb,
            data             jsonb       not null default '{}'::jsonb,
            revisions        integer     not null default 0,
            searches_used    integer     not null default 0,
            retrievals_used  integer     not null default 0,
            judgements_used  integer     not null default 0,
            ceiling_usd      numeric(12, 6),
            paused_at        timestamptz,
            paused_reason    text,
            last_error       text,
            course_id        bigint      references courses (id),
            correlation_id   text,
            created_at       timestamptz not null default now(),
            updated_at       timestamptz not null default now()
        )
        """
    )
    # CP-AC-14 again, from the other end: a second setup conversation cannot
    # be opened while one is still open.
    op.execute(
        "create unique index planner_sessions_one_open_idx on planner_sessions ((true)) "
        "where status in ('intake', 'planning', 'awaiting_approval', 'paused')"
    )
    op.execute("create index planner_sessions_status_idx on planner_sessions (status, updated_at)")
    op.execute(
        "alter table courses add constraint courses_session_fk "
        "foreign key (session_id) references planner_sessions (id)"
    )

    # ------------------------------------------------- topics, subtopics
    op.execute(
        """
        create table topics (
            id            bigserial primary key,
            course_id     bigint      not null references courses (id) on delete cascade,
            position      integer     not null,
            title         text        not null,
            summary       text,
            scheduled_day integer     not null,
            status        text        not null default 'planned'
                                      check (status in ('planned', 'in_progress', 'done')),
            created_at    timestamptz not null default now(),
            unique (course_id, position)
        )
        """
    )
    op.execute(
        """
        create table subtopics (
            id         bigserial primary key,
            topic_id   bigint      not null references topics (id) on delete cascade,
            position   integer     not null,
            title      text        not null,
            status     text        not null default 'planned'
                                   check (status in ('planned', 'in_progress', 'done')),
            created_at timestamptz not null default now(),
            unique (topic_id, position)
        )
        """
    )

    # -------------------------------------------------- syllabus versions
    # M8. A revision supersedes rather than edits, so what was offered stays
    # on the record for the audit trail in PRD section 7.2.
    op.execute(
        """
        create table syllabus_versions (
            id            bigserial primary key,
            session_id    bigint      not null references planner_sessions (id) on delete cascade,
            version       integer     not null,
            status        text        not null default 'presented'
                                      check (status in
                                          ('presented', 'superseded', 'approved', 'expired')),
            content       jsonb       not null,
            presented_at  timestamptz,
            superseded_at timestamptz,
            created_at    timestamptz not null default now(),
            unique (session_id, version)
        )
        """
    )

    # ----------------------------------------------------- read list items
    # ADR 0009: the extract lives here, with the decision, the reason and
    # which judge made it, because Phase 3 writes quizzes from this text and
    # Phase 4 grades it. A URL alone is not a deliverable.
    #
    # The unique index on (session_id, url_canonical) is MR-AC-6: the same
    # page surfaced for two topics is stored once.
    op.execute(
        """
        create table read_list_items (
            id                bigserial primary key,
            session_id        bigint      not null references planner_sessions (id)
                                          on delete cascade,
            course_id         bigint      references courses (id) on delete cascade,
            topic_id          bigint      references topics (id) on delete set null,
            topic_index       integer     not null,
            url               text        not null,
            url_canonical     text        not null,
            domain            text        not null,
            title             text,
            extract           text,
            extract_truncated boolean     not null default false,
            published_at      timestamptz,
            paywalled         boolean     not null default false,
            score             double precision,
            score_relative    double precision,
            decision          text        not null check (decision in ('accepted', 'rejected')),
            reason            text        not null,
            judge             text        not null check (judge in ('score', 'model')),
            retrieved_at      timestamptz,
            created_at        timestamptz not null default now(),
            unique (session_id, url_canonical)
        )
        """
    )
    op.execute("create index read_list_topic_idx on read_list_items (session_id, topic_index)")
    op.execute(
        "create index read_list_domain_idx on read_list_items (session_id, domain) "
        "where decision = 'accepted'"
    )

    # ------------------------------------------------------- model_calls
    # The spend ledger. ADR 0008's amendment makes this the one table written
    # outside the single run transaction: the gateway commits a row as soon
    # as a call returns, because a ceiling enforced from spend that is only
    # recorded on success would never trip for the repeating crash it exists
    # to bound. Append only, never read back as domain state.
    #
    # cost_usd is nullable on purpose. Null means the provider reported no
    # cost and no price table entry matched, and cost_source says which of
    # the three cases applies. Zero is a free call and is not the same thing.
    op.execute(
        """
        create table model_calls (
            id             bigserial primary key,
            budget_scope   text        not null,
            run_id         uuid,
            task_slot      text        not null,
            model          text        not null,
            tokens_in      integer,
            tokens_out     integer,
            cost_usd       numeric(12, 6),
            cost_source    text        not null
                                       check (cost_source in ('provider', 'table', 'unknown')),
            latency_ms     integer,
            attempts       integer     not null default 1,
            outcome        text        not null
                                       check (outcome in ('ok', 'schema_violation', 'error')),
            error_class    text,
            correlation_id text,
            created_at     timestamptz not null default now()
        )
        """
    )
    op.execute("create index model_calls_scope_idx on model_calls (budget_scope)")
    op.execute("create index model_calls_created_idx on model_calls (created_at)")
    op.execute("create index model_calls_run_idx on model_calls (run_id) where run_id is not null")


def downgrade() -> None:
    op.execute("drop table if exists model_calls")
    op.execute("drop table if exists read_list_items")
    op.execute("drop table if exists syllabus_versions")
    op.execute("drop table if exists subtopics")
    op.execute("drop table if exists topics")
    # courses and planner_sessions reference one another, so both directions
    # come off before either table does.
    op.execute("alter table courses drop constraint if exists courses_session_fk")
    op.execute(
        "alter table planner_sessions drop constraint if exists planner_sessions_course_id_fkey"
    )
    op.execute("drop table if exists courses")
    op.execute("drop table if exists planner_sessions")
    op.execute("drop index if exists events_available_idx")
    op.execute("alter table events drop column if exists available_at")
    op.execute("alter table events drop constraint events_source_check")
    op.execute(
        "alter table events add constraint events_source_check "
        "check (source in ('telegram', 'timer'))"
    )
