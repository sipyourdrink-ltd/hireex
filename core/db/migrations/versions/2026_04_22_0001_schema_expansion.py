"""schema expansion: native facets + provenance + dedup + freshness

Revision ID: 2026_04_22_0001
Revises: 2026_04_21_0002
Create Date: 2026-04-22

Ticket 310 (ADR-011, stack-optimization spec 2026-04-22). Adds ten
nullable columns to both user-facing tables (``job_listings`` and
``job_scores``):

- ``job_type``            : native facet (full-time/part-time/contract/intern)
- ``seniority_level``     : native facet (entry/mid/senior/staff/director)
- ``industries``          : JSONB list[str] of native LinkedIn facets
- ``job_functions``       : JSONB list[str] of native LinkedIn facets
- ``first_seen``          : TIMESTAMPTZ — first time we observed this row
- ``last_seen``           : TIMESTAMPTZ — most recent observation
- ``search_query``        : TEXT — query that surfaced the job (provenance)
- ``search_location``     : TEXT — location that surfaced the job
- ``dedup_hash``          : TEXT (indexed) — ADR-011 canonical SHA256 digest
- ``low_competition``     : BOOL — derived, populated by a later ticket

Idempotent: ``ADD COLUMN IF NOT EXISTS`` + ``CREATE INDEX IF NOT EXISTS``
so re-applying against a DB that already has some of the columns (e.g.
a partial prior apply) is a no-op rather than a hard failure.

Non-destructive: every new column is nullable. Downgrade drops indexes
first, then columns. No existing columns are touched.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_22_0001"
down_revision = "2026_04_21_0002"
branch_labels = None
depends_on = None


# (column_name, pg_type_literal) — pg type is the exact SQL rendered into
# ADD COLUMN IF NOT EXISTS. Kept as a string to stay outside any Alembic
# type-reflection subtlety; JSONB/TIMESTAMPTZ are vanilla Postgres types.
NEW_COLUMNS: list[tuple[str, str]] = [
    ("job_type", "TEXT"),
    ("seniority_level", "TEXT"),
    ("industries", "JSONB"),
    ("job_functions", "JSONB"),
    ("first_seen", "TIMESTAMPTZ"),
    ("last_seen", "TIMESTAMPTZ"),
    ("search_query", "TEXT"),
    ("search_location", "TEXT"),
    ("dedup_hash", "TEXT"),
    ("low_competition", "BOOLEAN"),
]

TARGET_TABLES: tuple[str, ...] = ("job_listings", "job_scores")


def _dedup_index_name(table: str) -> str:
    return f"idx_{table}_dedup_hash"


def upgrade() -> None:
    """Add ten nullable columns + a ``dedup_hash`` index on both tables.

    Uses raw ``ADD COLUMN IF NOT EXISTS`` / ``CREATE INDEX IF NOT EXISTS``
    to make re-application against a partially-migrated DB a no-op.
    """
    for table in TARGET_TABLES:
        for name, pg_type in NEW_COLUMNS:
            op.execute(
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {pg_type}",
            )
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {_dedup_index_name(table)} "
            f"ON {table} (dedup_hash)",
        )


def downgrade() -> None:
    """Reverse of upgrade. Drop indexes first, then columns."""
    for table in TARGET_TABLES:
        op.execute(f"DROP INDEX IF EXISTS {_dedup_index_name(table)}")
        for name, _pg_type in reversed(NEW_COLUMNS):
            # Use SQLAlchemy drop_column for symmetry with 2026_04_21_0001;
            # IF EXISTS for idempotence against partial prior state.
            op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {name}")
