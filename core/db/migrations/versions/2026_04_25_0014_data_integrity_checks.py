"""DB bughunt R2: missing CHECK constraints on score / cost columns.

Revision ID: 2026_04_25_0014
Revises:    2026_04_25_0013
Create Date: 2026-04-25

Bughunt round-2 audit (``dev/reports/bughunt-r2-2026-04-25-db.md``)
flagged three integrity gaps:

* ``job_scores.unified_score`` had no DB-side range check; the model
  carries ``ge=0, le=100`` but Pydantic validation only fires on the
  Python side, leaving raw SQL inserts unguarded.
* ``model_calls.cost_cents_actual`` / ``cost_cents_charged`` had no
  ``>= 0`` guard, so a negative cost (would-be refund routed to the
  wrong column) could land silently and skew finance reports.
* ``wallet_ledger.balance_after_cents`` had no ``>= 0`` guard. The
  business invariant is "balance is non-negative" but a code regression
  could persist a negative snapshot.

All four scoring axes (``match`` / ``penalty`` / ``risk`` / ``friction``)
get the same 0..100 guard for symmetry with ``unified_score`` — the
``ck_*_range`` constraints already live on ``job_listings`` (pre-genesis)
but were never replicated when MT-01 carved ``job_scores`` out.

Strict additive: ``upgrade`` only adds CHECK constraints; ``downgrade``
drops them. ``CHECK`` validation of existing rows is implicit (Postgres
validates by default). All historical rows respected the invariants in
practice — the application path constructs scores via Pydantic models —
so the DDL should not raise.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0014"
down_revision = "2026_04_25_0013"
branch_labels = None
depends_on = None


# ---------------------------------------------------------------------
# Score-range CHECKs on job_scores. Twins of pre-genesis' job_listings
# constraints; same predicate so the optimiser cost is identical.
# ---------------------------------------------------------------------
_JOB_SCORE_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "ck_job_scores_match_range",
        "match_score IS NULL OR (match_score >= 0 AND match_score <= 100)",
    ),
    (
        "ck_job_scores_penalty_range",
        "penalty_score IS NULL OR (penalty_score >= 0 AND penalty_score <= 100)",
    ),
    (
        "ck_job_scores_risk_range",
        "risk_score IS NULL OR (risk_score >= 0 AND risk_score <= 100)",
    ),
    (
        "ck_job_scores_friction_range",
        "friction_score IS NULL OR (friction_score >= 0 AND friction_score <= 100)",
    ),
    (
        "ck_job_scores_unified_range",
        "unified_score IS NULL OR (unified_score >= 0 AND unified_score <= 100)",
    ),
)


# ---------------------------------------------------------------------
# Non-negativity guards on the wallet + per-call audit. Negative cost
# or balance is a business-rule violation (refunds are signed via
# ``wallet_ledger.kind = 'refund'``, never via a negative cost cell).
# ---------------------------------------------------------------------
_MODEL_CALLS_CHECKS: tuple[tuple[str, str], ...] = (
    ("ck_model_calls_cost_actual_nonneg", "cost_cents_actual >= 0"),
    ("ck_model_calls_cost_charged_nonneg", "cost_cents_charged >= 0"),
)


_WALLET_LEDGER_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "ck_wallet_ledger_balance_after_nonneg",
        "balance_after_cents >= 0",
    ),
)


def _add_check(table: str, name: str, predicate: str) -> None:
    """Add a CHECK constraint guarded by an idempotent ``DO`` block.

    Postgres has no ``ADD CONSTRAINT IF NOT EXISTS`` so the catalog
    probe via ``pg_constraint`` is the canonical idempotency pattern.
    """
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                 WHERE conname = '{name}'
            ) THEN
                EXECUTE 'ALTER TABLE {table} '
                        'ADD CONSTRAINT {name} CHECK ({predicate})';
            END IF;
        END
        $$
        """,
    )


def _drop_check(table: str, name: str) -> None:
    """Drop a CHECK constraint if present (idempotent rollback)."""
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")


def upgrade() -> None:
    """Install the missing range / non-negativity CHECKs."""
    for name, predicate in _JOB_SCORE_CHECKS:
        _add_check("job_scores", name, predicate)
    for name, predicate in _MODEL_CALLS_CHECKS:
        _add_check("model_calls", name, predicate)
    for name, predicate in _WALLET_LEDGER_CHECKS:
        _add_check("wallet_ledger", name, predicate)


def downgrade() -> None:
    """Remove the constraints; data untouched."""
    for name, _ in _WALLET_LEDGER_CHECKS:
        _drop_check("wallet_ledger", name)
    for name, _ in _MODEL_CALLS_CHECKS:
        _drop_check("model_calls", name)
    for name, _ in _JOB_SCORE_CHECKS:
        _drop_check("job_scores", name)
