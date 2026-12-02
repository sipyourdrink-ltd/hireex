"""MT-29: extend model_calls status CHECK to include 'orphaned'.

Revision ID: 2026_04_25_0018
Revises:    2026_04_25_0017
Create Date: 2026-04-25

The authorising_sweep (MT-29) flips stale pre-rows to ``'orphaned'``
when the worker crashed before firing the LLM call (no
``or_generation_id``). This migration adds ``'orphaned'`` to the
allowed values on any existing CHECK constraint guarding
``model_calls.status``.

If no CHECK exists (the column was added in 0012 without one), the
``upgrade`` is a no-op and the ``downgrade`` is likewise harmless —
Postgres silently ignores ``DROP CONSTRAINT IF EXISTS`` on a missing
name.

Additive: no data removed.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0018"
down_revision = "2026_04_25_0017"
branch_labels = None
depends_on = None

# Constraint name used when we add the CHECK here for the first time
# (i.e. it did not exist from migration 0012).
_CONSTRAINT = "ck_model_calls_status_values"

_ALLOWED = (
    "'authorising'",
    "'completed'",
    "'rejected_by_or'",
    "'orphaned'",
)

_PREDICATE = f"status IN ({', '.join(_ALLOWED)})"


def upgrade() -> None:
    """Add or replace the status CHECK to include 'orphaned'.

    The ALTER TABLE statements run directly inside the DO block — using
    EXECUTE here would force inner-quote escaping on the constraint
    predicate (``'authorising'`` etc.), which the original draft of
    this migration got wrong and shipped a broken upgrade. Static DDL
    in a DO block does not need EXECUTE.
    """
    op.execute(
        f"""
        DO $$
        BEGIN
            -- Drop the old constraint if it already exists (it may have
            -- been added without 'orphaned'). Re-adding with the full
            -- set is atomic within the DO block.
            IF EXISTS (
                SELECT 1 FROM pg_constraint
                 WHERE conname = '{_CONSTRAINT}'
            ) THEN
                ALTER TABLE model_calls
                    DROP CONSTRAINT {_CONSTRAINT};
            END IF;
            ALTER TABLE model_calls
                ADD CONSTRAINT {_CONSTRAINT}
                CHECK ({_PREDICATE});
        END
        $$
        """,
    )


def downgrade() -> None:
    """Remove the constraint (leaves column unconstrained)."""
    op.execute(
        f"ALTER TABLE model_calls DROP CONSTRAINT IF EXISTS {_CONSTRAINT}",
    )
