"""MT-157 — Add ``agent_dead_letter`` table for unrecoverable RQ failures.

Revision ID: 2026_04_26_0014
Revises: 2026_04_26_0013
Create Date: 2026-04-26

Ticket: ``dev/tickets/closed/2026-04-26-mt-157-rq-failure-ttl-no-deadletter.md``

RQ's failed-job registry expires after 7 days. After that the operator
loses every artefact (stack trace, args, worker hostname) needed to
correlate "user X reported their agent crashed last week" with any
forensic evidence. The dead-letter table is a persistent fallback so
the operator can investigate after a fix lands.

The table is additive-only:

* ``id``           — surrogate PK.
* ``run_id``       — UUID of the originating ``agent_runs`` row.
* ``user_id``      — owning user (mirrored for fast per-tenant queries).
* ``registry_name``— RQ registry name that was being executed.
* ``exc_repr``     — repr of the terminal exception class + message.
* ``traceback``    — formatted traceback (8 KiB cap on insert).
* ``payload``      — JSONB of the args passed to the job body.
* ``inserted_at``  — TIMESTAMPTZ default ``now()``.

Retained 90 days by ``core.maintenance.retention.run_retention_sweep``.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "2026_04_26_0014"
down_revision = "2026_04_26_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the ``agent_dead_letter`` table."""
    op.create_table(
        "agent_dead_letter",
        sa.Column(
            "id",
            sa.BigInteger,
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column(
            "registry_name",
            sa.String(length=128),
            nullable=False,
        ),
        sa.Column(
            "exc_repr",
            sa.String(length=512),
            nullable=False,
        ),
        sa.Column(
            "traceback",
            sa.Text(),
            nullable=False,
        ),
        sa.Column(
            "payload",
            postgresql.JSONB,
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "inserted_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_agent_dead_letter_user_inserted",
        "agent_dead_letter",
        ["user_id", "inserted_at"],
    )
    op.create_index(
        "ix_agent_dead_letter_run_id",
        "agent_dead_letter",
        ["run_id"],
    )


def downgrade() -> None:
    """Drop the dead-letter table."""
    op.drop_index("ix_agent_dead_letter_run_id", table_name="agent_dead_letter")
    op.drop_index(
        "ix_agent_dead_letter_user_inserted",
        table_name="agent_dead_letter",
    )
    op.drop_table("agent_dead_letter")
