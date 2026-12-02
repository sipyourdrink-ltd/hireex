"""MT-957 — ``maintenance_run_log`` sidecar table for the live-logs drawer.

Revision ID: 2026_05_01_0006
Revises:    2026_05_01_0005
Create Date: 2026-05-01

Backs the SSE-driven "live logs" drawer on the admin Ops Runner page.
Sidecar (not a column on ``maintenance_runs.error``) so the operator
sees the full INFO/WARN/ERROR breadcrumb of a run, not just the
terminal exception. ``ON DELETE CASCADE`` ties the lifecycle to the
parent audit row so retention sweeps clean both surfaces in one shot.

Schema:

* ``id``      BIGSERIAL PK.
* ``run_id``  BIGINT FK → ``maintenance_runs(id)`` ON DELETE CASCADE.
* ``ts``      TIMESTAMPTZ NOT NULL DEFAULT now().
* ``level``   TEXT NOT NULL — ``info``/``warn``/``error`` (TEXT to
              avoid an enum migration when a future caller adds
              ``debug``/``fatal``).
* ``message`` TEXT NOT NULL — capped at 4 KiB by the writer in
              :mod:`core.maintenance.log_tap`.

``idx_maintenance_run_log_run_ts`` on ``(run_id, id)`` drives both the
runs-scoped read path and the SSE generator's id-cursor pagination
off one composite index.

Idempotent (``IF NOT EXISTS`` everywhere). GRANTs match migration
0005's runtime-tables fix so ``app_user_login`` (the API/worker DSN
role) can both read (SSE poll) and write (log_tap helper).
"""

from __future__ import annotations

from alembic import op


revision: str = "2026_05_01_0006"
down_revision: str | tuple[str, ...] | None = "2026_05_01_0005"
branch_labels: tuple[str, ...] | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``maintenance_run_log`` table + index + runtime GRANTs."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS maintenance_run_log (
            id      BIGSERIAL PRIMARY KEY,
            run_id  BIGINT      NOT NULL
                    REFERENCES maintenance_runs(id) ON DELETE CASCADE,
            ts      TIMESTAMPTZ NOT NULL DEFAULT now(),
            level   TEXT        NOT NULL,
            message TEXT        NOT NULL
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_maintenance_run_log_run_ts "
        "ON maintenance_run_log (run_id, id)",
    )
    op.execute(
        "GRANT SELECT, INSERT ON maintenance_run_log TO app_user_login",
    )
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE maintenance_run_log_id_seq "
        "TO app_user_login",
    )


def downgrade() -> None:
    """Tear down artefacts (observability-only data loss is expected)."""
    op.execute(
        "REVOKE SELECT, INSERT ON maintenance_run_log FROM app_user_login",
    )
    op.execute(
        "REVOKE USAGE, SELECT ON SEQUENCE maintenance_run_log_id_seq "
        "FROM app_user_login",
    )
    op.execute("DROP INDEX IF EXISTS idx_maintenance_run_log_run_ts")
    op.execute("DROP TABLE IF EXISTS maintenance_run_log")
