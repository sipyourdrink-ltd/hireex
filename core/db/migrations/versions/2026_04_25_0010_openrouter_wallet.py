"""MT-16: OpenRouter wallet substrate, audit, cost-plus markup.

Revision ID: 2026_04_25_0010
Revises:    2026_04_25_0009
Create Date: 2026-04-25

Wave 5-2 / MT-16 — per-user OpenRouter API keys, pre-paid wallet,
per-call audit, and cost-plus markup. Strict additive: no
``op.drop_*`` in :func:`upgrade`. The wallet ledger and per-call audit
rows are immutable; ``downgrade`` tears the new artefacts down (audit
data lost on rollback is finance telemetry — no corpus loss).

Adds:

* ``users``: ``openrouter_key_hash``, ``openrouter_key_id``,
  ``wallet_balance_cents``, ``wallet_lifetime_topup_cents``,
  ``monthly_credit_cents``, ``monthly_credit_resets_at``.
* ``job_scores``: ``model_used``, ``prompt_tokens``,
  ``completion_tokens``, ``cost_cents_actual``, ``cost_cents_charged``.
* New tables ``model_calls`` and ``wallet_ledger``.

The runtime wallet column on ``users`` is ``wallet_balance_cents``
(NOT ``wallet_cents`` — earlier MT-13 stub used the latter name; the
authoritative MT-16 contract is ``wallet_balance_cents``). The MT-13
monthly-credit cron now references the canonical column.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2026_04_25_0010"
down_revision = "2026_04_25_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add wallet columns + audit tables; additive only."""
    # ---- users: OpenRouter key handles + wallet bookkeeping ----
    op.add_column(
        "users",
        sa.Column("openrouter_key_hash", sa.Text(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("openrouter_key_id", sa.Text(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "wallet_balance_cents",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "wallet_lifetime_topup_cents",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "monthly_credit_cents",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "monthly_credit_resets_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )

    # ---- job_scores: per-row model + cost audit ----
    op.add_column(
        "job_scores",
        sa.Column("model_used", sa.Text(), nullable=True),
    )
    op.add_column(
        "job_scores",
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
    )
    op.add_column(
        "job_scores",
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
    )
    op.add_column(
        "job_scores",
        sa.Column("cost_cents_actual", sa.Integer(), nullable=True),
    )
    op.add_column(
        "job_scores",
        sa.Column("cost_cents_charged", sa.Integer(), nullable=True),
    )

    # ---- model_calls: append-only per-call audit ----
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

    # ---- wallet_ledger: signed-amount append-only journal ----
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


def downgrade() -> None:
    """Tear down the new artefacts; corpus rows untouched."""
    op.execute("DROP INDEX IF EXISTS idx_wallet_ledger_user_created")
    op.execute("DROP TABLE IF EXISTS wallet_ledger")

    op.execute("DROP INDEX IF EXISTS idx_model_calls_model_created")
    op.execute("DROP INDEX IF EXISTS idx_model_calls_user_created")
    op.execute("DROP TABLE IF EXISTS model_calls")

    op.drop_column("job_scores", "cost_cents_charged")
    op.drop_column("job_scores", "cost_cents_actual")
    op.drop_column("job_scores", "completion_tokens")
    op.drop_column("job_scores", "prompt_tokens")
    op.drop_column("job_scores", "model_used")

    op.drop_column("users", "monthly_credit_resets_at")
    op.drop_column("users", "monthly_credit_cents")
    op.drop_column("users", "wallet_lifetime_topup_cents")
    op.drop_column("users", "wallet_balance_cents")
    op.drop_column("users", "openrouter_key_id")
    op.drop_column("users", "openrouter_key_hash")
