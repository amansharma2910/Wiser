"""Course-planner v2: active days per week on the course.

One column. A learner who studies five days a week gets a course whose
calendar length is derived from the study-day estimate (ADR 0016), and the
Phase 3 slot picker reads the same value to choose study days (ADR 0006
parameter 26).

The default of 7 is the backfill: every course created before this revision
was planned as if the learner studied daily, so 7 is what it already means,
and its stored dates do not move. The planner record needs no change,
because active days lives in its jsonb intake alongside the other answers.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "alter table courses add column active_days smallint not null default 7 "
        "constraint courses_active_days_check check (active_days between 1 and 7)"
    )


def downgrade() -> None:
    op.execute("alter table courses drop column active_days")
