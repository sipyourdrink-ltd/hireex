"""MT-360 — companies_seed table for the techmap (Israeli) seed dataset.

Revision ID: 2026_04_26_0018
Revises:    2026_04_26_0017
Create Date: 2026-04-26

Ticket: ``dev/tickets/closed/2026-04-26-mt-360-techmap-israeli-company-seed.md``

The dataset itself (~7,950 JSON files under
``~/IdeaProjects/cloned/techmap/companies``) is NOT loaded by the
migration — JSON files are not packaged with the deploy artefact and
the staging DB is decoupled from any single workstation's clone. The
table is created here and populated post-deploy via
``scripts/import_companies_seed.py`` (idempotent upsert keyed on
``cp_number``).

Schema mirrors the techmap JSON shape (see
``dev/runbooks/data-sources.md`` for the full mapping table).
``cp_number`` is the 9-digit Israeli company-registry id (ח.פ); kept
as ``VARCHAR(16)`` to absorb leading zeros that strict-int parsing
would drop.

ATS handle columns (``greenhouse_id`` / ``lever_id`` / ``breezy_id`` /
``comeet_id``) get partial indices so the URL-resolver lookups stay
seek-bound; the ``is_active`` partial index serves the "near me"
shortlist gate.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "2026_04_26_0018"
down_revision = "2026_04_26_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create ``companies_seed`` plus its lookup indices."""
    op.create_table(
        "companies_seed",
        sa.Column("cp_number", sa.String(16), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column("size_band", sa.String(4), nullable=True),
        sa.Column("website_url", sa.Text(), nullable=True),
        sa.Column("careers_url", sa.Text(), nullable=True),
        sa.Column("linkedin_id", sa.Text(), nullable=True),
        sa.Column("linkedin_num", sa.Text(), nullable=True),
        sa.Column("crunchbase_id", sa.Text(), nullable=True),
        sa.Column("ivc_id", sa.Text(), nullable=True),
        sa.Column("finder_id", sa.Text(), nullable=True),
        sa.Column("x_id", sa.Text(), nullable=True),
        sa.Column("facebook_id", sa.Text(), nullable=True),
        sa.Column("breezy_id", sa.Text(), nullable=True),
        sa.Column("comeet_id", sa.Text(), nullable=True),
        sa.Column("greenhouse_id", sa.Text(), nullable=True),
        sa.Column("lever_id", sa.Text(), nullable=True),
        sa.Column(
            "addresses",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "is_multinational",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    # Partial indices on the ATS handle columns — most rows have NULL
    # there, so a partial index is dramatically smaller than a full one.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_companies_seed_greenhouse "
        "ON companies_seed (greenhouse_id) "
        "WHERE greenhouse_id IS NOT NULL",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_companies_seed_lever "
        "ON companies_seed (lever_id) WHERE lever_id IS NOT NULL",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_companies_seed_breezy "
        "ON companies_seed (breezy_id) WHERE breezy_id IS NOT NULL",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_companies_seed_comeet "
        "ON companies_seed (comeet_id) WHERE comeet_id IS NOT NULL",
    )
    # The "near me" shortlist gate filters on is_active = true; keep
    # it indexed for the upcoming /triage feature flag (MT-361).
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_companies_seed_active "
        "ON companies_seed (is_active) WHERE is_active = TRUE",
    )


def downgrade() -> None:
    """Drop the table and its supporting indices (additive change)."""
    op.execute("DROP INDEX IF EXISTS idx_companies_seed_active")
    op.execute("DROP INDEX IF EXISTS idx_companies_seed_comeet")
    op.execute("DROP INDEX IF EXISTS idx_companies_seed_breezy")
    op.execute("DROP INDEX IF EXISTS idx_companies_seed_lever")
    op.execute("DROP INDEX IF EXISTS idx_companies_seed_greenhouse")
    op.drop_table("companies_seed")
