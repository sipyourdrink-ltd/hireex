"""Persist posting observations within each owner's discovery run."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021_run_postings"
down_revision: str | None = "0020_drop_billing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Old runs have no reliable membership. Only runs created after this revision
    # can distinguish a genuinely empty result from missing historical evidence.
    op.add_column(
        "discovery_runs",
        sa.Column("membership_tracked", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.alter_column("discovery_runs", "membership_tracked", server_default=sa.true())
    op.create_table(
        "discovery_run_postings",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column(
            "posting_id",
            sa.Uuid(),
            sa.ForeignKey("job_postings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "run_id", "posting_id"),
        sa.ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            ondelete="CASCADE",
        ),
    )
    op.execute("ALTER TABLE discovery_run_postings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE discovery_run_postings FORCE ROW LEVEL SECURITY")
    owner = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
    op.execute(
        f"CREATE POLICY run_postings_self ON discovery_run_postings "
        f"USING (user_id = {owner}) WITH CHECK (user_id = {owner})"
    )
    op.execute("GRANT SELECT, INSERT ON discovery_run_postings TO hireex_app")


def downgrade() -> None:
    op.drop_table("discovery_run_postings")
    op.drop_column("discovery_runs", "membership_tracked")
