"""Bind each stored score to the exact posting text it was computed from.

Revision ID: 0010_scoring_hash
Revises: 0009_discovery
Create Date: 2026-12-08

Evidence quotes are grounded against the posting text at scoring time. If a
re-ingest rewrites the posting body, a cached score's quotes may no longer be
substrings of the posting, so the cache must miss. ``posting_hash`` stores the
SHA-256 of the exact text used; the service compares it on every read and
rescoring rewrites both the hash and the result.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_scoring_hash"
down_revision: str | None = "0009_discovery"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "job_scores",
        sa.Column("posting_hash", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("job_scores", "posting_hash")
