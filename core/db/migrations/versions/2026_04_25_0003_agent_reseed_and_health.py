"""MT-14 — Agent re-seed columns + ``agent_health_snapshots`` table.

Revision ID: 2026_04_25_0003
Revises: 2026_04_25_0002
Create Date: 2026-04-25

Ticket ``dev/tickets/closed/2026-04-25-mt-14-agent-set-and-forget-rework.md``.

Additive-only migration. Adds the durable scheduling state to
``agent_signal_channels`` (re-seed query in
:mod:`core.agents.reseed` reads these on every tick) and creates the
new ``agent_health_snapshots`` table that stores periodic per-user
health captures consumed by :func:`/agent/health`.

Hard rule from the ticket: **no destructive operations**. The user's
accumulated agent-collected data is sacred. ``upgrade()`` is purely
additive; ``downgrade()`` removes only what ``upgrade()`` added,
columns + index + table — never the underlying ``agent_signal_channels``
rows.

Indexes
-------
* ``ix_agent_signal_channels_next_fire_at_status`` — partial index on
  ``(next_fire_at, status)`` filtered to ``status != 'quarantined'``;
  the hot-path :func:`reseed_due_channels` query needs it. Without it,
  a Seq Scan on a growing table tanks tick latency.
* ``ix_agent_health_snapshots_user_captured`` — supports
  ``GET /agent/health`` "latest snapshot per user" lookups.

Backfill is a no-op: the new columns ship with sensible defaults
(``status='active'``, ``consecutive_failures=0``, ``poll_freq_seconds=0``
meaning "use adapter default"), and ``next_fire_at`` is left ``NULL``
so existing rows are picked up on the first tick after deploy.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "2026_04_25_0003"
down_revision = "2026_04_25_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add re-seed columns + create ``agent_health_snapshots``."""
    # 1. Additive columns on agent_signal_channels.
    op.execute(
        "ALTER TABLE agent_signal_channels "
        "ADD COLUMN IF NOT EXISTS next_fire_at TIMESTAMP WITH TIME ZONE",
    )
    op.execute(
        "ALTER TABLE agent_signal_channels ADD COLUMN IF NOT EXISTS last_status TEXT",
    )
    op.execute(
        "ALTER TABLE agent_signal_channels ADD COLUMN IF NOT EXISTS last_error TEXT",
    )
    op.execute(
        "ALTER TABLE agent_signal_channels "
        "ADD COLUMN IF NOT EXISTS consecutive_failures INTEGER NOT NULL "
        "DEFAULT 0",
    )
    op.execute(
        "ALTER TABLE agent_signal_channels "
        "ADD COLUMN IF NOT EXISTS quarantined_until TIMESTAMP WITH TIME ZONE",
    )
    op.execute(
        "ALTER TABLE agent_signal_channels "
        "ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active'",
    )

    # Partial index — the hot-path reseed query filters on these exact
    # predicates.  CREATE INDEX IF NOT EXISTS so re-runs are free.
    op.execute(
        "CREATE INDEX IF NOT EXISTS "
        "ix_agent_signal_channels_next_fire_at_status "
        "ON agent_signal_channels (next_fire_at, status) "
        "WHERE status != 'quarantined'",
    )

    # 2. New table — agent_health_snapshots.
    op.create_table(
        "agent_health_snapshots",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            nullable=True,
            comment=(
                "Nullable for v1 single-user. MT-02 introduces a "
                "users.id column; once that is wired, the API layer "
                "fills this on capture and the column tightens to "
                "NOT NULL via a follow-up migration."
            ),
        ),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("queue_depth", sa.Integer(), nullable=False),
        sa.Column("current_task_id", sa.Text(), nullable=True),
        if_not_exists=True,
    )
    op.create_index(
        "ix_agent_health_snapshots_user_captured",
        "agent_health_snapshots",
        ["user_id", "captured_at"],
        if_not_exists=True,
    )


def downgrade() -> None:
    """Remove only what ``upgrade()`` added.

    The ``agent_signal_channels`` rows themselves are untouched —
    those carry the operator's accumulated agent state (last fired
    timestamps etc.) and must survive a rollback.
    """
    op.execute(
        "DROP INDEX IF EXISTS ix_agent_health_snapshots_user_captured",
    )
    op.execute("DROP TABLE IF EXISTS agent_health_snapshots")
    op.execute(
        "DROP INDEX IF EXISTS ix_agent_signal_channels_next_fire_at_status",
    )
    for col in (
        "status",
        "quarantined_until",
        "consecutive_failures",
        "last_error",
        "last_status",
        "next_fire_at",
    ):
        op.execute(
            f"ALTER TABLE agent_signal_channels DROP COLUMN IF EXISTS {col}",
        )
