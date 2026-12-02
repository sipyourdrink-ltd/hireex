"""scoring axes and user action

Revision ID: 2026_04_21_0001
Revises:
Create Date: 2026-04-21

Adds the six v2 scoring axes (``role_fit``, ``stack_match``, ``ai_depth``,
``salary_potential``, ``growth``, ``tailoring_hint``) and three user-action
columns (``user_action``, ``user_action_ts``, ``user_action_reason``) to
both user-facing rows: ``job_listings`` (single-user default path) and
``job_scores`` (multi-user path introduced in closed ticket 110).

Non-destructive: every new column is nullable. Downgrade drops them
in reverse order; no data loss on existing columns.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

# MT-22 re-stitched the chain root: the original ``down_revision = None``
# was flipped to ``"2026_04_21_0000"`` so ``alembic upgrade head`` from
# an empty Postgres has the ``job_listings`` / ``filtered_jobs`` /
# ``job_scores`` tables already in place when this migration's
# ``op.add_column`` loop runs. See
# ``2026_04_21_0000_pre_genesis.py`` for the materialised legacy schema.
revision = "2026_04_21_0001"
down_revision = "2026_04_21_0000"
branch_labels = None
depends_on = None


SCORE_AXES: list[tuple[str, sa.types.TypeEngine]] = [
    ("role_fit", sa.Integer()),
    ("stack_match", sa.Integer()),
    ("ai_depth", sa.Integer()),
    ("salary_potential", sa.Integer()),
    ("growth", sa.Integer()),
    ("tailoring_hint", sa.Text()),
]

USER_ACTION_COLS: list[tuple[str, sa.types.TypeEngine]] = [
    # user_action ∈ {'applied','skipped','next', NULL} — the eval ground truth.
    ("user_action", sa.Text()),
    ("user_action_ts", sa.DateTime(timezone=True)),
    ("user_action_reason", sa.Text()),
]

TARGET_TABLES: tuple[str, ...] = ("job_listings", "job_scores")


def upgrade() -> None:
    """Add nullable score-axis + user-action columns to both user-facing tables."""
    for table in TARGET_TABLES:
        for name, type_ in SCORE_AXES + USER_ACTION_COLS:
            op.add_column(table, sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    """Reverse of upgrade. Drops all nine columns from both tables."""
    for table in TARGET_TABLES:
        for name, _ in reversed(SCORE_AXES + USER_ACTION_COLS):
            op.drop_column(table, name)
