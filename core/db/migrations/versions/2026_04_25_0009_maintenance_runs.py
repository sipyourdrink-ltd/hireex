"""MT-13: ``maintenance_runs`` audit table for the in-process scheduler.

Revision ID: 2026_04_25_0009
Revises:    2026_04_25_0006
Create Date: 2026-04-25

Ticket: ``dev/tickets/open/2026-04-25-mt-13-retention-and-caps-sweeper.md``.

Adds the ``maintenance_runs`` audit table consumed by the APScheduler
booted alongside the RQ ``api-worker``. Each scheduled job opens a row
on entry, updates it on completion (or on exception), so operators can
read the heart-beat off ``ORDER BY id DESC`` without grepping logs.

Strict additive — :func:`upgrade` creates artefacts only, no
``op.drop_*``. Downgrade tears the table down; the audit data lost on
rollback is telemetry-only (no corpus rows touched).

The down-revision is ``2026_04_25_0006`` because MT-09 (Lemon Squeezy
billing) and any 0007/0008 maintenance heads have not landed in this
branch as of 2026-04-25; the migration sits cleanly on top of MT-11's
``agent_runs`` head.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0009"
# Re-pointed at integration: MT-07 (0007) and MT-09 (0008) shipped
# first; this chains behind 0008 to keep the linear chain intact.
down_revision = "2026_04_25_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the ``maintenance_runs`` table + supporting index."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS maintenance_runs (
            id            BIGSERIAL PRIMARY KEY,
            name          TEXT        NOT NULL,
            started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at   TIMESTAMPTZ,
            ok            BOOLEAN,
            rows_touched  INTEGER     NOT NULL DEFAULT 0,
            error         TEXT
        )
        """,
    )
    # Hot-path: the health snapshot job reads the most-recent row per
    # job-name to decide whether a job is alive. ``DESC`` index gets
    # us O(1) lookup of ``MAX(started_at)`` for any given name.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_maintenance_runs_name_started "
        "ON maintenance_runs (name, started_at DESC)",
    )


def downgrade() -> None:
    """Tear down the ``maintenance_runs`` artefacts (audit-only; no corpus loss)."""
    op.execute("DROP INDEX IF EXISTS idx_maintenance_runs_name_started")
    op.execute("DROP TABLE IF EXISTS maintenance_runs")
