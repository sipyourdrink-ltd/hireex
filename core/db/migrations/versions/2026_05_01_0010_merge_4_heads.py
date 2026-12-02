"""Merge 4 alembic heads landed concurrently 2026-05-01.

Revision ID: 2026_05_01_0010
Revises: 2026_05_01_0006, 2026_05_01_0007, 2026_05_01_0008, 2026_05_01_0009
Create Date: 2026-05-01 16:00:00.000000

Empty merge — only purpose is to collapse the 4 heads that share parent
2026_05_01_0005 (grant_app_user_login_recent_tables) into a single tip
so ``alembic upgrade head`` succeeds again.

Heads merged:
- 0006_maintenance_run_log    (MT-957 ops live-logs drawer)
- 0007_rls_users_and_pgvector (Batch U RLS hardening)
- 0008_growth_tables          (Batch V growth campaigns)
- 0009_user_scoring_prefs     (Batch W scoring features)
"""
from __future__ import annotations

# revision identifiers, used by Alembic.
revision = "2026_05_01_0010"
down_revision = (
    "2026_05_01_0006",
    "2026_05_01_0007",
    "2026_05_01_0008",
    "2026_05_01_0009",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    """No-op merge."""


def downgrade() -> None:
    """No-op merge."""
