"""Drop the LLM resale wallet, per-user provider sub-keys and model charging.

Revision ID: 2026_05_02_0002
Revises:    2026_05_02_0001
Create Date: 2026-05-02

LLM calls now run only on each user's own provider key. The application
no longer mints per-user sub-keys from an operator management key, keeps
no prepaid wallet, charges no per-call price, grants no included monthly
model credit and runs no free-model pool on an operator key. This
migration removes the storage those paths used:

* tables ``wallet_ledger``, ``model_calls`` and ``free_pool_cache``;
* ``users`` columns ``openrouter_key_hash``, ``openrouter_key_id``,
  ``openrouter_limit_cents``, ``wallet_balance_cents``,
  ``wallet_lifetime_topup_cents``, ``monthly_credit_cents``,
  ``monthly_credit_resets_at`` and ``pro_taster_quota_used_in_cycle``
  (their CHECK constraints go with them);
* ``job_scores`` columns ``cost_cents_actual`` and ``cost_cents_charged``
  (``model_used`` / ``prompt_tokens`` / ``completion_tokens`` stay as
  informational usage);
* ``pricing_config`` columns ``monthly_credit_cents`` and
  ``plus_pro_taster_quota``;
* wallet top-up rows in ``payment_processor_products``
  (``hireex_kind = 'topup'``).

The optional subscription tables (plans, snapshots, invoices, processor
catalogue) are untouched. No data is seeded.

Downgrade recreates the dropped tables and columns empty, with their
original column types and the main indexes. Dropped rows, balances,
row-level-security policies and grants on the recreated tables are not
restored, and neither are the CHECK constraints (non-negative balances,
ledger integrity). Recreated NOT NULL columns get a ``DEFAULT`` so they
can be added to existing rows; ``pricing_config.monthly_credit_cents``
therefore comes back with ``DEFAULT 0``, which it did not have before.
Both directions are idempotent (``IF EXISTS`` / ``IF NOT EXISTS``).
"""

from __future__ import annotations

from alembic import op


revision: str = "2026_05_02_0002"
down_revision: str | None = "2026_05_02_0001"
branch_labels = None
depends_on = None


_USER_COLUMNS: tuple[tuple[str, str], ...] = (
    ("openrouter_key_hash", "TEXT"),
    ("openrouter_key_id", "TEXT"),
    ("openrouter_limit_cents", "INTEGER NOT NULL DEFAULT 0"),
    ("wallet_balance_cents", "INTEGER NOT NULL DEFAULT 0"),
    ("wallet_lifetime_topup_cents", "INTEGER NOT NULL DEFAULT 0"),
    ("monthly_credit_cents", "INTEGER NOT NULL DEFAULT 0"),
    ("monthly_credit_resets_at", "TIMESTAMPTZ"),
    ("pro_taster_quota_used_in_cycle", "INTEGER NOT NULL DEFAULT 0"),
)

_JOB_SCORE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("cost_cents_actual", "INTEGER"),
    ("cost_cents_charged", "INTEGER"),
)

_PRICING_CONFIG_COLUMNS: tuple[tuple[str, str], ...] = (
    ("monthly_credit_cents", "INTEGER NOT NULL DEFAULT 0"),
    ("plus_pro_taster_quota", "INTEGER"),
)

_TABLES: tuple[str, ...] = ("wallet_ledger", "model_calls", "free_pool_cache")


def _drop_columns(table: str, columns: tuple[tuple[str, str], ...]) -> None:
    for column, _ in columns:
        op.execute(f"ALTER TABLE IF EXISTS {table} DROP COLUMN IF EXISTS {column}")


def _add_columns(table: str, columns: tuple[tuple[str, str], ...]) -> None:
    for column, ddl in columns:
        op.execute(
            f"ALTER TABLE IF EXISTS {table} ADD COLUMN IF NOT EXISTS {column} {ddl}",
        )


def upgrade() -> None:
    """Drop the resale wallet storage."""
    for table in _TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table}")
    _drop_columns("users", _USER_COLUMNS)
    _drop_columns("job_scores", _JOB_SCORE_COLUMNS)
    _drop_columns("pricing_config", _PRICING_CONFIG_COLUMNS)
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.payment_processor_products') IS NOT NULL THEN
                DELETE FROM payment_processor_products WHERE hireex_kind = 'topup';
            END IF;
        END
        $$
        """,
    )


def downgrade() -> None:
    """Recreate the dropped structure empty (data is not restored)."""
    _add_columns("users", _USER_COLUMNS)
    _add_columns("job_scores", _JOB_SCORE_COLUMNS)
    _add_columns("pricing_config", _PRICING_CONFIG_COLUMNS)
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS model_calls (
            id                   BIGSERIAL PRIMARY KEY,
            user_id              UUID NOT NULL
                                      REFERENCES users (id)
                                      ON DELETE CASCADE,
            job_id               INTEGER
                                      REFERENCES job_listings (id)
                                      ON DELETE SET NULL,
            model                TEXT NOT NULL,
            prompt_tokens        INTEGER,
            completion_tokens    INTEGER,
            cost_cents_actual    INTEGER NOT NULL DEFAULT 0,
            cost_cents_charged   INTEGER NOT NULL DEFAULT 0,
            or_generation_id     TEXT,
            tier_min             TEXT,
            status               TEXT NOT NULL DEFAULT 'completed',
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_model_calls_user_created "
        "ON model_calls (user_id, created_at DESC)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_model_calls_model_created "
        "ON model_calls (model, created_at DESC)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_model_calls_status_created "
        "ON model_calls (status, created_at DESC)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_model_calls_job_id "
        "ON model_calls (job_id) WHERE job_id IS NOT NULL",
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS wallet_ledger (
            id                   BIGSERIAL PRIMARY KEY,
            user_id              UUID NOT NULL
                                      REFERENCES users (id)
                                      ON DELETE CASCADE,
            kind                 TEXT NOT NULL
                                      CHECK (kind IN (
                                        'topup', 'spend',
                                        'monthly_credit_refill',
                                        'refund', 'manual_adjustment'
                                      )),
            amount_cents         INTEGER NOT NULL,
            balance_after_cents  INTEGER NOT NULL,
            ref_table            TEXT,
            ref_id               TEXT,
            note                 TEXT,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_wallet_ledger_user_created "
        "ON wallet_ledger (user_id, created_at DESC)",
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS free_pool_cache (
            key           TEXT        PRIMARY KEY,
            slugs         JSONB       NOT NULL DEFAULT '[]',
            refreshed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )
