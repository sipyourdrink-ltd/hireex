"""MT-874: ``notifications`` table for the in-app inbox.

Revision ID: 2026_05_01_0004
Revises:    2026_05_01_0003
Create Date: 2026-05-01

Status: excluded-pending-rewrite. Clean-room reconstruction written from
the SQL that remains in ``api/routes/notifications.py`` (list, SSE tail
and dismiss queries), its unit tests and the later GRANT revision
``2026_05_01_0005``. There is no ORM model for this table and no backend
writer yet; it is not a copy of an earlier revision.

Adds:

* ``notifications`` — one row per in-app notification for a ``users``
  row. ``kind`` is free text: the route documents a seed set
  (``SEED_KINDS``) but states that unknown kinds still flow through, so
  no CHECK constraint is installed. ``dismissed_at`` is the soft-delete
  stamp; ``read_at`` is surfaced to the client.
* ``ix_notifications_user_inbox`` — partial index over the open inbox
  (``dismissed_at IS NULL``) keyed on ``(user_id, created_at DESC)``,
  matching the route's filter and ordering.

The ``id`` column is a UUID with a server-side default so writers need
no sequence privilege; ``2026_05_01_0005`` grants table privileges to
the runtime role and grants no sequence usage.

Deliberately NOT created here: the runtime-role GRANT, which
``2026_05_01_0005`` owns.

Strict additive: :func:`upgrade` creates artefacts only. Downgrade drops
the index and the table.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_05_01_0004"
down_revision: str | tuple[str, ...] | None = "2026_05_01_0003"
branch_labels: tuple[str, ...] | None = None
depends_on: str | None = None


_TABLE = "notifications"
_IDX_USER_INBOX = "ix_notifications_user_inbox"


def upgrade() -> None:
    """Create the ``notifications`` table and its open-inbox partial index."""
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_TABLE} (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id       UUID NOT NULL
                          REFERENCES users (id) ON DELETE CASCADE,
            kind          TEXT NOT NULL,
            title         TEXT NOT NULL,
            body          TEXT,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            read_at       TIMESTAMPTZ,
            dismissed_at  TIMESTAMPTZ
        )
        """,
    )
    # Every read path filters ``user_id = :uid AND dismissed_at IS NULL``
    # and orders by ``created_at``; the partial predicate keeps dismissed
    # rows out of the index.
    op.execute(
        f"""
        CREATE INDEX IF NOT EXISTS {_IDX_USER_INBOX}
            ON {_TABLE} (user_id, created_at DESC)
            WHERE dismissed_at IS NULL
        """,
    )


def downgrade() -> None:
    """Drop the partial index and the ``notifications`` table."""
    op.execute(f"DROP INDEX IF EXISTS {_IDX_USER_INBOX}")
    op.execute(f"DROP TABLE IF EXISTS {_TABLE}")
