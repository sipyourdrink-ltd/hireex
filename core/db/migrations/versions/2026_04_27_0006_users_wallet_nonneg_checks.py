"""MT-582 — non-negativity CHECKs on users wallet / quota cents columns.

Revision ID: 2026_04_27_0006
Revises:    2026_04_27_0005
Create Date: 2026-04-27

The non-negativity guard exists on ``wallet_ledger.balance_after_cents``
(migration 0014) but the runtime ``users.wallet_balance_cents`` column
that callers gate against has no DB-side floor. Under the MT-580 race
shape (pgbouncer AUTOCOMMIT + concurrent ``consume_call``) two
coroutines can race a stale ``SELECT FOR UPDATE`` and persist a
clobbered balance; even after MT-580's ``lock_scope`` fix, a code
regression that skips the ``max(0, balance - amount)`` clamp would
silently land a negative balance with no DB-level safety net. Same
gap on the four sibling cents columns (lifetime topup / monthly credit
/ pro-taster / OR limit) — finance reconciliation cannot spot the bug
because the monitoring panel only reads ``wallet_balance_cents``.

This migration:

1. Snapshots any existing rows that violate ``cents >= 0`` to
   ``dev/reports/mt-582-pre-checks-<ts>.csv`` (one row per offender,
   dump driver-side) BEFORE the ALTER. Postgres validates a CHECK on
   ALTER and would refuse the ADD if violators exist; the snapshot
   file is the operator's forensic trail when they have to hand-audit
   and reconcile before re-running the migration.
2. ``ADD CONSTRAINT IF NOT EXISTS`` (via the catalog probe pattern from
   migration 0014) on the five columns. Idempotent on repeat runs.

Downgrade drops the constraints; data untouched.
"""

from __future__ import annotations

import csv
from datetime import UTC, datetime
import io
import logging
from pathlib import Path

from alembic import op
import sqlalchemy as sa

revision: str = "2026_04_27_0006"
down_revision: str | None = "2026_04_27_0005"
branch_labels = None
depends_on = None


logger = logging.getLogger(__name__)


# Column-name → constraint-name pairs. Keep the predicate symmetric
# across the five cents columns so the optimiser cost is identical
# (single-column scan, no NULL handling — every column is NOT NULL).
_USER_CENTS_CHECKS: tuple[tuple[str, str], ...] = (
    ("wallet_balance_cents", "ck_users_wallet_balance_nonneg"),
    ("wallet_lifetime_topup_cents", "ck_users_wallet_lifetime_topup_nonneg"),
    ("monthly_credit_cents", "ck_users_monthly_credit_nonneg"),
    ("pro_taster_quota_used_in_cycle", "ck_users_pro_taster_quota_nonneg"),
    ("openrouter_limit_cents", "ck_users_openrouter_limit_nonneg"),
)


def _add_check_nonneg(column: str, name: str) -> None:
    """Add a ``column >= 0`` CHECK guarded by an idempotent ``DO`` block.

    Mirrors the helper from migration 0014: Postgres has no
    ``ADD CONSTRAINT IF NOT EXISTS`` so the catalog probe via
    ``pg_constraint`` is the canonical idempotency pattern.
    """
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                 WHERE conname = '{name}'
            ) THEN
                EXECUTE 'ALTER TABLE users '
                        'ADD CONSTRAINT {name} CHECK ({column} >= 0)';
            END IF;
        END
        $$
        """,
    )


def _drop_check(name: str) -> None:
    """Drop the named CHECK if it exists (idempotent rollback)."""
    op.execute(f"ALTER TABLE users DROP CONSTRAINT IF EXISTS {name}")


def _snapshot_negative_rows() -> None:
    """Forensic dump of any pre-existing negative cents rows.

    Writes one CSV row per (user_id, column, value) so an operator can
    eyeball the offenders before the ALTER runs. If the SELECT returns
    no rows we skip the file write entirely. The CSV is best-effort —
    a permission error writing into ``dev/reports/`` is logged and
    swallowed so the upgrade still proceeds (the ALTER will surface
    any violation as a hard CheckViolation regardless).
    """
    bind = op.get_bind()
    where_clauses: list[str] = []
    select_terms: list[str] = []
    for column, _ in _USER_CENTS_CHECKS:
        where_clauses.append(f"{column} < 0")
        select_terms.append(f"{column}")

    try:
        result = bind.execute(
            sa.text(
                f"SELECT id, email, "  # noqa: S608 — column list is a fixed const.
                f"{', '.join(select_terms)} "
                f"FROM users "
                f"WHERE {' OR '.join(where_clauses)}",
            ),
        )
        rows = list(result.mappings())
    except Exception:
        logger.warning(
            "MT-582: pre-check snapshot failed; ALTER will surface "
            "any violation as CheckViolation",
            exc_info=True,
        )
        return

    if not rows:
        logger.info("MT-582: no negative cents rows; snapshot skipped")
        return

    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target_dir = Path("dev/reports")
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"mt-582-pre-checks-{ts}.csv"
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["user_id", "email", *select_terms])
        for r in rows:
            writer.writerow(
                [r["id"], r.get("email"), *(r[c] for c in select_terms)],
            )
        target.write_text(buf.getvalue(), encoding="utf-8")
        logger.warning(
            "MT-582: snapshotted %d negative-cents row(s) to %s — "
            "operator MUST hand-audit before the ALTER lands",
            len(rows),
            target,
        )
    except OSError:
        logger.warning(
            "MT-582: could not write snapshot to %s; "
            "ALTER will surface CheckViolation if rows persist",
            target_dir,
            exc_info=True,
        )


def upgrade() -> None:
    """Snapshot pre-existing violators, then add the CHECK constraints."""
    # Step 1 — forensic snapshot. Best-effort; the ALTER below is the
    # authoritative gate.
    _snapshot_negative_rows()
    # Step 2 — add the five CHECKs.
    for column, name in _USER_CENTS_CHECKS:
        _add_check_nonneg(column, name)


def downgrade() -> None:
    """Drop the five CHECK constraints; rows untouched."""
    for _, name in _USER_CENTS_CHECKS:
        _drop_check(name)
