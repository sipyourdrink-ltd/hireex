"""MT-810 — indexes on ``users`` for the /admin/users sort + filter axes.

Revision ID: 2026_04_30_0003
Revises:    2026_04_30_0002
Create Date: 2026-04-30

The /admin/users console gained sort=created_at|last_active|spend|
agent_runs|email|plan + filter axes (plan, is_admin, has_nerd_pack,
deleted_at, signed_up_after, plan_started_at_after) in MT-810. Without
explicit indexes the planner falls back to a bitmap scan on the whole
``users`` table — fine on a 100-row dev fixture, painful at 100k rows
where every operator dashboard poll triggers a full sort.

Three covering indexes — each mirrors a concrete query path:

* ``idx_users_created_at`` (``created_at DESC``) — default list sort.
* ``idx_users_plan_created_at`` (``plan, created_at DESC``) — filter
  ``WHERE plan = 'plus'`` + sort by signup, the most common operator
  view (cohort drill-down on a paid plan).
* ``idx_users_active_created_at`` — partial index on
  ``deleted_at IS NULL`` for the default ``only_active=true`` path; the
  filter-by-NULL predicate is selectively cheaper than scanning every
  tombstoned row when the dataset is mostly deleted accounts (a future
  prod state we plan for explicitly).

All three are ``CREATE INDEX IF NOT EXISTS`` so a re-run on a partially
applied schema is idempotent. ``CONCURRENTLY`` is intentionally omitted —
Alembic transactional DDL is incompatible with concurrent index builds,
and the table is small enough today that a non-concurrent build is
sub-second. Production replays the migration during a maintenance window;
if the table ever exceeds the 30 s threshold the operator should run
``CREATE INDEX CONCURRENTLY`` by hand and stamp this revision.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_30_0003"
down_revision: str | None = "2026_04_30_0002"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the three /admin/users hot-path indexes."""
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_users_created_at ON users (created_at DESC)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_users_plan_created_at "
        "ON users (plan, created_at DESC)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_users_active_created_at "
        "ON users (created_at DESC) WHERE deleted_at IS NULL",
    )


def downgrade() -> None:
    """Drop the indexes; nothing else to roll back."""
    op.execute("DROP INDEX IF EXISTS idx_users_active_created_at")
    op.execute("DROP INDEX IF EXISTS idx_users_plan_created_at")
    op.execute("DROP INDEX IF EXISTS idx_users_created_at")
