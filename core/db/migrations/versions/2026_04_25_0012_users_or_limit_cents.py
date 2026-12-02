"""MT-23: per-user OpenRouter limit + model_calls status (cost-runaway L4 + L3).

Revision ID: 2026_04_25_0012
Revises:    2026_04_25_0010
Create Date: 2026-04-25

Wave 5b / MT-23 — five-layer paid-model cost-runaway defence. This
migration ships the structural cache column for L4 plus the
``model_calls.status`` column the L3 wallet pre-row + L4 OR-result
flip writes to.

Adds:

* ``users.openrouter_limit_cents`` — non-null integer cents, default 0.
  Mirrors the OR Management API's per-key ``limit`` so the API can
  short-circuit "what's this user's cap?" lookups without round-tripping
  to OpenRouter. ``compute_user_or_limit(user)`` is the canonical
  computation; ``sync_user_or_limit(user)`` writes both OR-side and the
  cache column in one shot.
* ``model_calls.status`` — text, non-null, default ``'completed'``.
  Values: ``'authorising'`` (pre-row, before OR call lands),
  ``'completed'`` (OR returned 2xx), ``'rejected_by_or'`` (OR returned
  402 / credit-limit reached → an L1/L2/L3 escape, klaxon-fires).

Strict additive: no ``op.drop_*`` in :func:`upgrade`. Downgrade tears
the new columns + index off — no data loss outside the cache itself
(the authoritative limit lives in OpenRouter's database).

NOTE on ``down_revision``: ``2026_04_25_0010`` is the predecessor in
this worktree's base (MT-19 hadn't merged here yet; the orchestrator
re-stitches the chain at integration so MT-19 lands as 0011 and this
migration becomes 0012 with ``down_revision='2026_04_25_0011'``).
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2026_04_25_0012"
down_revision = "2026_04_25_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the L3+L4 cache columns (additive)."""
    op.add_column(
        "users",
        sa.Column(
            "openrouter_limit_cents",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "model_calls",
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'completed'"),
        ),
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_model_calls_status_created "
        "ON model_calls (status, created_at DESC)",
    )


def downgrade() -> None:
    """Drop the new columns. OR-side limits + ``model_calls`` data unaffected."""
    op.execute("DROP INDEX IF EXISTS idx_model_calls_status_created")
    op.drop_column("model_calls", "status")
    op.drop_column("users", "openrouter_limit_cents")
