"""MT-907 — add ``email_outbox.suppressed_at`` + fix stats conflation.

Revision ID: 2026_04_27_0013
Revises:    2026_04_27_0012
Create Date: 2026-04-27

Fixes two related problems in the email outbox:

1. ``_mark_suppressed`` was setting ``sent_at = now()`` so suppressed
   rows dropped out of the partial pending-index but also counted as
   "sent" in the worker stats and Grafana series — cost-canary alerted
   on fake outbound volume.

2. The pending-row SELECT did not filter ``suppressed_at IS NOT NULL``,
   so a race between a DLQ re-arm and a post-unsubscribe drain could
   still attempt delivery.

Fix: separate ``suppressed_at TIMESTAMPTZ NULL`` column. Worker sets
this instead of ``sent_at``; dashboard queries can now distinguish
``sent``, ``suppressed``, and ``dead_lettered`` as three counters.

Backfill: existing rows where ``last_error = 'suppressed'`` have their
``suppressed_at`` set to their ``sent_at`` value; ``sent_at`` is then
cleared so they no longer inflate the sent counter.

Index updates:
* ``idx_email_outbox_pending`` gains ``AND suppressed_at IS NULL``
  predicate so the worker SELECT stays on the partial index.
* ``uq_email_outbox_idem`` gains ``AND suppressed_at IS NULL`` so
  a suppressed recipient can be re-enrolled (unblocked) without the
  idempotency guard blocking the new row.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision: str = "2026_04_27_0013"
down_revision: str | None = "2026_04_27_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add suppressed_at, backfill, rebuild affected indexes."""
    # 1. Add column — nullable so existing rows are not affected.
    op.add_column(
        "email_outbox",
        sa.Column(
            "suppressed_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )

    # 2. Backfill: rows previously marked suppressed via sent_at.
    op.execute(
        """
        UPDATE email_outbox
           SET suppressed_at = sent_at,
               sent_at       = NULL
         WHERE last_error = 'suppressed'
           AND sent_at IS NOT NULL
           AND suppressed_at IS NULL
        """,
    )

    # 3. Rebuild the pending-row partial index so the worker SELECT
    #    stays on the index after the new predicate is added.
    op.execute("DROP INDEX IF EXISTS idx_email_outbox_pending")
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_email_outbox_pending "
        "ON email_outbox (next_retry) "
        "WHERE sent_at IS NULL "
        "  AND dead_lettered_at IS NULL "
        "  AND suppressed_at IS NULL",
    )

    # 4. Rebuild the idempotency unique index so a suppressed address
    #    can receive mail again once re-subscribed (suppressed_at IS
    #    NOT NULL rows are excluded from the uniqueness constraint).
    op.execute("DROP INDEX IF EXISTS uq_email_outbox_idem")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_email_outbox_idem "
        "ON email_outbox (to_email, subject, body_hash) "
        "WHERE sent_at IS NULL "
        "  AND suppressed_at IS NULL",
    )


def downgrade() -> None:
    """Restore original indexes and drop suppressed_at."""
    # Restore indexes to their pre-MT-907 form.
    op.execute("DROP INDEX IF EXISTS uq_email_outbox_idem")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_email_outbox_idem "
        "ON email_outbox (to_email, subject, body_hash) "
        "WHERE sent_at IS NULL",
    )

    op.execute("DROP INDEX IF EXISTS idx_email_outbox_pending")
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_email_outbox_pending "
        "ON email_outbox (next_retry) "
        "WHERE sent_at IS NULL "
        "  AND dead_lettered_at IS NULL",
    )

    # Un-backfill: move suppressed_at back to sent_at for rows we
    # backfilled (identified by last_error = 'suppressed').
    op.execute(
        """
        UPDATE email_outbox
           SET sent_at       = suppressed_at,
               suppressed_at = NULL
         WHERE last_error = 'suppressed'
           AND suppressed_at IS NOT NULL
           AND sent_at IS NULL
        """,
    )

    op.drop_column("email_outbox", "suppressed_at")
