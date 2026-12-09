"""Add the local-model columns to ``user_settings``.

Revision ID: 2026_12_02_0001
Revises:    2026_12_03_0003
Create Date: 2026-12-02

A user can run every LLM call on their own Ollama server (``backend =
"ollama"``, see ``core.llm.local``). The server address and the chosen
model are stored per user, apart from the OpenRouter ``base_url`` and
``model_*`` columns, so switching between local models and an own key
loses neither setting.

Both columns are nullable ``TEXT``; ``NULL`` base URL means the install's
default address. Both directions are idempotent.
"""

from __future__ import annotations

from alembic import op


revision: str = "2026_12_02_0001"
down_revision: str | None = "2026_12_03_0003"
branch_labels = None
depends_on = None


_TABLE = "user_settings"
_COLUMNS: tuple[str, ...] = ("llm_local_base_url", "llm_local_model")


def upgrade() -> None:
    """Add the nullable local-model columns."""
    for column in _COLUMNS:
        op.execute(f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS {column} TEXT")


def downgrade() -> None:
    """Drop the local-model columns."""
    for column in _COLUMNS:
        op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS {column}")
