"""MT-19: Admin console + preflight invite-only mode (additive).

Revision ID: 2026_04_25_0011
Revises:    2026_04_25_0010
Create Date: 2026-04-25

Wave 5b / MT-19 — preflight gate, admin console, audit trail. Strict
additive: no ``op.drop_*`` in :func:`upgrade`. Adds four new tables,
two columns on ``users``, and seeds two ULTRA-admin rows (idempotent
``ON CONFLICT (email) DO NOTHING``) plus one regular admin row.

Adds:

* ``pending_invitations`` — visitor-requested access in preflight mode.
  Partial-unique index ``(email) WHERE status = 'pending'`` blocks two
  open requests for one email; resolved rows (approved / rejected /
  spam) keep their history.
* ``approved_invitations`` — operator-approved emails; primary keyed by
  email so the auth route can short-circuit on lookup.
* ``admin_audit`` — append-only log of every mutating admin action.
* ``app_settings`` — single-row config (``mode`` + future flips). Seed
  ``('mode', '"preflight"')`` so a fresh DB ships behind the gate.
* ``users.is_ultra_admin`` — env-allowlist mirrored to the row on first
  login so ``require_ultra_admin`` can short-circuit on the row.
* ``users.deleted_at`` — RGDP soft-delete tombstone consumed by the
  admin "Soft-delete (RGDP)" action.

No admin rows are seeded. Operators grant admin and ultra-admin through
the allow-list settings in ``core.config.AdminSettings``; the flag is
mirrored to the row on first login.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2026_04_25_0011"
down_revision = "2026_04_25_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add invitation + audit + settings tables; flip ultra-admin flags."""
    # ---- users.is_ultra_admin (env-mirrored allowlist) ------------------
    op.add_column(
        "users",
        sa.Column(
            "is_ultra_admin",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    # ---- users.deleted_at (RGDP soft-delete tombstone) -------------------
    op.add_column(
        "users",
        sa.Column(
            "deleted_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )

    # ---- pending_invitations --------------------------------------------
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pending_invitations (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            email           CITEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'pending'
                              CHECK (status IN (
                                'pending', 'approved', 'rejected', 'spam'
                              )),
            requested_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            referer         TEXT,
            ip              INET,
            user_agent      TEXT,
            note            TEXT,
            approved_at     TIMESTAMPTZ,
            approved_by     UUID REFERENCES users (id) ON DELETE SET NULL,
            rejected_at     TIMESTAMPTZ,
            rejected_reason TEXT
        )
        """,
    )
    # Partial-unique on ``email`` for open-pending rows only — keeps
    # historical rejected/approved rows for the same email intact.
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_pending_invitations_email_open "
        "ON pending_invitations (email) WHERE status = 'pending'",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pending_invitations_status_requested "
        "ON pending_invitations (status, requested_at DESC)",
    )

    # ---- approved_invitations -------------------------------------------
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS approved_invitations (
            email        CITEXT PRIMARY KEY,
            approved_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            approved_by  UUID REFERENCES users (id) ON DELETE SET NULL
        )
        """,
    )

    # ---- admin_audit ----------------------------------------------------
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS admin_audit (
            id              BIGSERIAL PRIMARY KEY,
            actor_user_id   UUID REFERENCES users (id) ON DELETE SET NULL,
            action          TEXT NOT NULL,
            target          TEXT,
            payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_admin_audit_created "
        "ON admin_audit (created_at DESC)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_admin_audit_actor_created "
        "ON admin_audit (actor_user_id, created_at DESC)",
    )

    # ---- app_settings ---------------------------------------------------
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app_settings (
            key         TEXT PRIMARY KEY,
            value       JSONB NOT NULL,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_by  UUID REFERENCES users (id) ON DELETE SET NULL
        )
        """,
    )
    # Seed the mode key — preflight wins on a fresh DB, env or operator
    # toggle can override later.
    op.execute(
        sa.text(
            "INSERT INTO app_settings (key, value) "
            "VALUES ('mode', '\"preflight\"'::jsonb) "
            "ON CONFLICT (key) DO NOTHING",
        ),
    )



def downgrade() -> None:
    """Tear down the new artefacts; corpus rows untouched."""
    op.execute("DROP INDEX IF EXISTS idx_admin_audit_actor_created")
    op.execute("DROP INDEX IF EXISTS idx_admin_audit_created")
    op.execute("DROP TABLE IF EXISTS admin_audit")

    op.execute("DROP INDEX IF EXISTS idx_pending_invitations_status_requested")
    op.execute("DROP INDEX IF EXISTS uq_pending_invitations_email_open")
    op.execute("DROP TABLE IF EXISTS pending_invitations")

    op.execute("DROP TABLE IF EXISTS approved_invitations")
    op.execute("DROP TABLE IF EXISTS app_settings")

    op.drop_column("users", "deleted_at")
    op.drop_column("users", "is_ultra_admin")
