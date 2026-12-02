"""Promote 0-10 scoring axes from INTEGER to DOUBLE PRECISION (float).

User wants one-decimal resolution (e.g. 9.5, 7.3) on the 0-10 axes
(role_fit, stack_match, ai_depth, salary_potential, growth). INTEGER
truncates at insert time; FLOAT keeps the LLM's decimals as-is.

Idempotent via USING cast; non-destructive on existing integer data.

Revision ID: 2026_04_22_0002
Revises: 2026_04_22_0001
"""

from alembic import op

revision = "2026_04_22_0002"
down_revision = "2026_04_22_0001"
branch_labels = None
depends_on = None


_COLS = ("role_fit", "stack_match", "ai_depth", "salary_potential", "growth")
_TABLES = ("job_listings", "job_scores")


def upgrade() -> None:
    """Promote 0-10 axes to DOUBLE PRECISION, skipping absent columns.

    Historical state: the 2026_04_21_0001 migration was run against a
    schema where ``job_scores`` lacked the axis columns (they were added
    to ``job_listings`` only in practice). A plain ``ALTER TABLE`` therefore
    errors with ``column does not exist``. We wrap each statement in a
    ``DO`` block that checks ``information_schema.columns`` first so the
    migration is idempotent across both healthy and partially-migrated DBs.
    """
    for table in _TABLES:
        for col in _COLS:
            op.execute(
                f"""
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                         WHERE table_name = '{table}' AND column_name = '{col}'
                    ) THEN
                        EXECUTE 'ALTER TABLE {table} ALTER COLUMN {col} '
                             || 'TYPE DOUBLE PRECISION USING {col}::double precision';
                    END IF;
                END
                $$;
                """,
            )


def downgrade() -> None:
    for table in _TABLES:
        for col in _COLS:
            op.execute(
                f"""
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                         WHERE table_name = '{table}' AND column_name = '{col}'
                    ) THEN
                        EXECUTE 'ALTER TABLE {table} ALTER COLUMN {col} '
                             || 'TYPE INTEGER USING {col}::integer';
                    END IF;
                END
                $$;
                """,
            )
