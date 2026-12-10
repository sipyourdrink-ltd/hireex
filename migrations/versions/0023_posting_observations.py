"""Keep source evidence independently of discovery-run membership."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0023_posting_observations"
down_revision = "0022_public_observations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "posting_observations",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("posting_id", sa.Uuid(), sa.ForeignKey("job_postings.id", ondelete="CASCADE")),
        sa.Column("digest", sa.String(64)),
        sa.Column("canonical_url", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observation", JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "posting_id", "digest"),
    )
    op.create_index("ix_posting_observations_url", "posting_observations",
                    ["user_id", "canonical_url", "observed_at"])
    op.execute("""
        INSERT INTO posting_observations
        SELECT user_id, posting_id, encode(sha256(convert_to(obs::text,'UTF8')), 'hex'),
               obs->>'source', (obs->>'observed_at')::timestamptz, obs
        FROM discovery_run_postings CROSS JOIN LATERAL jsonb_array_elements(observations) AS obs
        ON CONFLICT DO NOTHING
    """)
    op.execute("ALTER TABLE posting_observations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE posting_observations FORCE ROW LEVEL SECURITY")
    owner = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
    op.execute(f"CREATE POLICY own_posting_observations ON posting_observations "
               f"USING (user_id = {owner}) WITH CHECK (user_id = {owner})")
    op.execute("GRANT SELECT, INSERT, DELETE ON posting_observations TO hireex_app")


def downgrade() -> None:
    op.drop_table("posting_observations")
