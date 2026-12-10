"""Bind cached scores to the exact model configuration without storing credentials.

Existing rows remain readable with a NULL digest. They miss the score cache
once, then the normal upsert records the digest of the configuration that
actually generated the replacement. Completion timestamps keep their existing
meaning, including when settings change while an earlier request is in flight.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018_model_config_fingerprint"
down_revision = "0017_demo_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job_scores", sa.Column("model_config_fingerprint", sa.String(64)))


def downgrade() -> None:
    op.drop_column("job_scores", "model_config_fingerprint")
