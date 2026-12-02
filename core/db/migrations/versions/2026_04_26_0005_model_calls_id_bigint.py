"""MT-143: ensure ``model_calls.id`` is BIGINT (matches BIGSERIAL on disk).

Revision ID: 2026_04_26_0005
Revises:    2026_04_26_0004
Create Date: 2026-04-26

The migration shipped ``id BIGSERIAL`` (MT-25, ``2026_04_25_0010``) but
the SQLModel mirror typed ``Optional[int]`` which SQLAlchemy maps to
``INTEGER`` (INT4). At ~50 calls/user/day × 100k MAU the column crosses
the 2,147,483,647 INT4 ceiling in ~14 months; the wallet path then
500s with ``OverflowError`` and stored rows beyond that point become
unreachable through the ORM.

In addition, several environments' ``model_calls`` survived from a
pre-BIGSERIAL draft where the column was created as ``SERIAL``. This
migration normalises both the column type AND the underlying sequence
to 64-bit, so a fresh-from-create_all dev DB matches a long-running
prod cluster.

The model-side fix lives in this same wave: ``ModelCall.id`` flips to
``Field(default=None, sa_column=Column(BigInteger, primary_key=True,
autoincrement=True))`` so future ``alembic check`` reports zero drift.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0005"
down_revision = "2026_04_26_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Promote ``model_calls.id`` and its sequence to 64-bit."""
    # 1. The column itself — idempotent: BIGINT → BIGINT is a no-op for
    #    Postgres, INT4 → BIGINT rewrites in-place (cheap; just widens).
    op.execute(
        "ALTER TABLE model_calls ALTER COLUMN id TYPE bigint",
    )

    # 2. The backing sequence. Some envs were seeded with a 32-bit
    #    sequence by an early ``CREATE TABLE`` draft; promote it to
    #    AS BIGINT so the next ``nextval()`` cannot overflow.
    op.execute(
        """
        DO $$
        DECLARE
            seq_name text;
        BEGIN
            SELECT pg_get_serial_sequence('public.model_calls', 'id')
              INTO seq_name;
            IF seq_name IS NOT NULL THEN
                EXECUTE 'ALTER SEQUENCE ' || seq_name || ' AS bigint';
            END IF;
        END
        $$
        """,
    )


def downgrade() -> None:
    """Revert ``model_calls.id`` to INTEGER (data-loss risk above 2^31)."""
    # Loss-free only when no row id exceeds 2^31 - 1. Cap-check first.
    op.execute(
        """
        DO $$
        DECLARE
            max_id bigint;
        BEGIN
            SELECT COALESCE(MAX(id), 0) INTO max_id FROM model_calls;
            IF max_id > 2147483647 THEN
                RAISE EXCEPTION 'model_calls.id contains values > INT4 max (% rows would be lost) — refusing downgrade', max_id;
            END IF;
        END
        $$
        """,
    )
    op.execute(
        "ALTER TABLE model_calls ALTER COLUMN id TYPE integer",
    )
    op.execute(
        """
        DO $$
        DECLARE
            seq_name text;
        BEGIN
            SELECT pg_get_serial_sequence('public.model_calls', 'id')
              INTO seq_name;
            IF seq_name IS NOT NULL THEN
                EXECUTE 'ALTER SEQUENCE ' || seq_name || ' AS integer';
            END IF;
        END
        $$
        """,
    )
