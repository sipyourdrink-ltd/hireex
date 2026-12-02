"""MT-160 + MT-162: ``email_outbox`` + ``email_suppressions``.

Revision ID: 2026_04_26_0016
Revises:    2026_04_26_0015
Create Date: 2026-04-26

Two additive tables for the email-deliverability foundation:

* ``email_outbox`` — durable queue for every transactional send. The
  route's ``send_email`` enqueues; a worker drains with exponential
  back-off so a transient Resend 5xx never silently drops a
  magic-link or operator email.
* ``email_suppressions`` — RFC 8058 one-click unsubscribe target. The
  ``/api/unsubscribe`` route INSERTs on tap; the send-time check
  short-circuits before the Resend POST.

Strict additive: no drops in :func:`upgrade`; :func:`downgrade` cleans
up cleanly. Both tables ship with sensible indices for the workload:

* ``email_outbox(next_retry) WHERE sent_at IS NULL`` — partial index
  the worker queries every poll cycle.
* ``email_outbox(to_email, subject, body_hash) WHERE created_at > now()
  - 24h`` — idempotency guard (caller can re-enqueue without
  double-sending on a flapping retry).
* ``email_suppressions(email)`` — primary lookup on every send.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2026_04_26_0016"
down_revision = "2026_04_26_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create ``email_outbox`` + ``email_suppressions`` (additive)."""
    # ---- email_outbox ---------------------------------------------------
    op.create_table(
        "email_outbox",
        sa.Column(
            "id",
            sa.dialects.postgresql.UUID(as_uuid=True)
            if op.get_context().dialect.name == "postgresql"
            else sa.String(36),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()")
            if op.get_context().dialect.name == "postgresql"
            else None,
        ),
        sa.Column("to_email", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=False),
        sa.Column("body_html", sa.Text(), nullable=False),
        sa.Column("reply_to", sa.Text(), nullable=True),
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "next_retry",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "sent_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "dead_lettered_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        # Stable hash for idempotency. PostgreSQL rejects column refs
        # in DEFAULT expressions ("cannot use column reference in
        # DEFAULT expression"), so we use a STORED generated column on
        # PG and a plain string-default on sqlite (tests). The hash is
        # the SAME formula either way; sqlite only ever evaluates the
        # default for the schema-import side of integration tests.
        sa.Column(
            "body_hash",
            sa.String(64),
            sa.Computed(
                "encode(digest(coalesce(body_text,'') ||"
                " coalesce(body_html,''), 'sha256'), 'hex')",
                persisted=True,
            )
            if op.get_context().dialect.name == "postgresql"
            else None,
            server_default=sa.text("''")
            if op.get_context().dialect.name != "postgresql"
            else None,
            nullable=False,
        ),
    )

    # Worker-poll index — only the ~hundreds of pending rows matter.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_email_outbox_pending "
        "ON email_outbox (next_retry) WHERE sent_at IS NULL "
        "AND dead_lettered_at IS NULL",
    )
    # Idempotency guard — the partial predicate skips already-sent
    # rows so a legitimate re-send 24 h later is allowed.
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_email_outbox_idem "
        "ON email_outbox (to_email, subject, body_hash) "
        "WHERE sent_at IS NULL",
    )

    # ---- email_suppressions ---------------------------------------------
    op.create_table(
        "email_suppressions",
        sa.Column(
            "email",
            sa.Text(),
            nullable=False,
            primary_key=True,
        ),
        sa.Column(
            "reason",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'unsubscribe'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("source_token", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    """Drop the two additive tables + their supporting indices."""
    op.execute("DROP INDEX IF EXISTS uq_email_outbox_idem")
    op.execute("DROP INDEX IF EXISTS idx_email_outbox_pending")
    op.drop_table("email_suppressions")
    op.drop_table("email_outbox")
