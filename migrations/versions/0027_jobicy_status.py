"""Store public Jobicy availability and the order of the next recheck."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "0027_jobicy_status"
down_revision = "0026_posting_boards"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "jobicy_status",
        sa.Column(
            "posting_id",
            sa.Uuid(),
            sa.ForeignKey("job_postings.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(7), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'closed', 'unknown', 'recheck')", name="jobicy_status_value"
        ),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON jobicy_status TO hireex_app")


def downgrade() -> None:
    op.drop_table("jobicy_status")
