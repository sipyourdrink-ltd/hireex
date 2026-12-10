"""Retain source observations on each owner-scoped run membership."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0022_public_observations"
down_revision: str | None = "0021_run_postings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "discovery_run_postings",
        sa.Column("observations", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.execute("GRANT UPDATE (observations) ON discovery_run_postings TO hireex_app")
    op.create_index(
        "ix_discovery_observation_history", "discovery_run_postings",
        ["user_id", "posting_id", "observed_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_discovery_observation_history", table_name="discovery_run_postings")
    op.drop_column("discovery_run_postings", "observations")
