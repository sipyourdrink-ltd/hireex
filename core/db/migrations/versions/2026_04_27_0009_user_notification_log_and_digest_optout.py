"""MT-637 — per-user notification cap (digest spam-storm guard).

Revision ID: 2026_04_27_0009
Revises:    2026_04_27_0008
Create Date: 2026-04-27

The daily-shortlist sender ships from two surfaces:

* score-flow completion (real-time, per-user batch);
* maintenance scheduler at 07:30 UTC (catch-up).

Without a per-user / per-day cap, an operator triggering
``/admin/maintenance/rescore`` on a model change → every user with
fresh scores gets a digest, possibly within minutes of the daily
cron's send. A user receiving 3 "your shortlist is ready" emails on
the same day marks one as spam → Resend logs the complaint →
reputation hit on the entire ``mail.hireex.ai`` domain.

This migration adds the persistence layer for the fix:

1. ``user_notification_log`` — one row per send attempt, indexed by
   ``(user_id, kind, sent_at DESC)`` so the cap query is a btree
   range scan instead of a seq scan.
2. ``users.email_digest_enabled`` — opt-out flag (defaults TRUE).
   Suppression is too coarse: a user who unsubscribes from the
   digest still wants magic-links.

The `send_for_user` short-circuit ("now() - sent_at < 20h") lives in
:mod:`core.maintenance.daily_shortlist_mail` and reads this table.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision: str = "2026_04_27_0009"
down_revision: str | None = "2026_04_27_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the log table and the per-user opt-out flag."""
    # Append-only audit table. ``user_id`` mirrors the type Postgres
    # gives ``users.id`` (uuid in prod). Use ``UUID`` so the FK lines
    # up; downgrade-safe because the column is the same shape on every
    # historical revision since 2025_11_01_0001_initial.
    op.create_table(
        "user_notification_log",
        sa.Column(
            "id",
            sa.BigInteger(),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column(
            "user_id",
            sa.dialects.postgresql.UUID(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "channel",
            sa.String(length=16),
            nullable=False,
            comment="email | push | sms (only 'email' for v1)",
        ),
        sa.Column(
            "kind",
            sa.String(length=64),
            nullable=False,
            comment=(
                "logical message type: daily_shortlist | weekly_digest | preflight | …"
            ),
        ),
        sa.Column(
            "sent_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        # Source surface lets the admin panel attribute a send to the
        # score-flow vs. the catch-up cron when the operator is
        # diagnosing a "user got two emails" complaint.
        sa.Column(
            "source",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'unknown'"),
            comment="score_flow | catch_up_cron | manual_admin | …",
        ),
    )
    op.create_index(
        "idx_user_notification_log_user_kind_sent_at",
        "user_notification_log",
        ["user_id", "kind", sa.text("sent_at DESC")],
    )

    # Per-user digest opt-out. NOT NULL + default TRUE keeps the
    # population path simple (no backfill needed; the existing
    # 'fresh scores' guard plus the new cap covers everyone).
    op.add_column(
        "users",
        sa.Column(
            "email_digest_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("TRUE"),
            comment=(
                "MT-637 — opt-out of the daily shortlist digest. "
                "Suppression is too coarse: a user who unsubscribes "
                "from the digest still wants magic-links."
            ),
        ),
    )


def downgrade() -> None:
    """Symmetric reversal — drop the column then the table."""
    op.drop_column("users", "email_digest_enabled")
    op.drop_index(
        "idx_user_notification_log_user_kind_sent_at",
        table_name="user_notification_log",
    )
    op.drop_table("user_notification_log")
