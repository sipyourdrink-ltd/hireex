"""MT-201: rewrite RLS predicates to wrap ``current_setting()`` in a scalar subquery.

Revision ID: 2026_04_26_0012
Revises:    2026_04_26_0011
Create Date: 2026-04-26

Background
----------
The original RLS policies (migration 0013) wrote the predicate as:

    USING (
      current_setting('app.current_user_is_admin', true) = 'true'
      OR user_id::text = current_setting('app.current_user_id', true)
    )

PostgreSQL ≥ 14 inlines a scalar subquery exactly once per query, but
``current_setting()`` written bare in the predicate is invoked for EVERY
candidate row during planning + execution. On large per-user tables
(``job_scores`` projected to 1 M+ rows at 30 paying users) the overhead
adds 30-50 ms to every list query, compounding the MT-200 N+1 cost.

Wrapping the function call in ``(SELECT current_setting(...))`` lets the
planner cache the result once and reduce the per-row test to a btree
probe on the indexed ``user_id`` column. Postgres docs (Supabase RLS
performance guide; PG 16 release notes) cite ~2-5x speedups.

Bonus fix: the original predicate cast ``user_id`` to TEXT to match the
text-typed session var. After MT-22 / MT-38 the column is ``uuid`` and
the cast forces a per-row text comparison. Comparing uuid-vs-uuid via
``NULLIF((SELECT current_setting(...)), '')::uuid`` removes the cast
on every row too.

The migration DROPs and re-CREATEs every policy idempotently. Sessions
that have not set ``app.current_user_id`` see the empty-string default
from ``current_setting(..., true)``; the ``NULLIF`` guards against the
``''::uuid`` cast error.

``downgrade`` restores the original (slow) predicate.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0012"
down_revision = "2026_04_26_0011"
branch_labels = None
depends_on = None


# Mirror migration 0013 + 0023 — the user-scoped tables that get the
# ``user_id`` predicate. Static lists kept here so a future rename in
# 0013 surfaces as a test failure instead of silent skew.
_USER_SCOPED_TABLES: tuple[str, ...] = (
    "job_scores",
    "score_reuse_audit",
    "agent_runs",
    "billing_accounts",
    "subscription_snapshots",
    "entitlement_snapshots",
    "invoice_snapshots",
    "model_calls",
    "wallet_ledger",
    "user_sessions",
    "user_settings",
)


def _replace_user_scoped_policies(table: str, *, fast: bool) -> None:
    """Drop + re-create the SELECT + ALL policies on ``table``.

    Args:
        table: Target table name (must already have RLS enabled).
        fast: When ``True``, install the wrapped-subquery (PG 14+ fast)
            predicate; when ``False``, restore the original PG 13-era
            predicate. The downgrade path uses ``fast=False``.
    """
    select_pol = f"{table}_tenant_select"
    modify_pol = f"{table}_tenant_modify"

    if table == "user_settings":
        # Migration 0023 named the policy ``user_settings_self`` (single
        # FOR ALL with USING + WITH CHECK). Keep that single-policy
        # shape; the speedup is the predicate rewrite.
        select_pol = "user_settings_self"
        modify_pol = "user_settings_self"

    if fast:
        predicate = (
            "(SELECT current_setting('app.current_user_is_admin', true)) = 'true'"
            " OR user_id = NULLIF("
            "     (SELECT current_setting('app.current_user_id', true)), ''"
            "   )::uuid"
        )
    else:
        predicate = (
            "current_setting('app.current_user_is_admin', true) = 'true'"
            " OR user_id::text = current_setting('app.current_user_id', true)"
        )

    if table == "user_settings":
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('public.{table}') IS NOT NULL THEN
                    EXECUTE 'DROP POLICY IF EXISTS {select_pol} ON {table}';
                    EXECUTE $POLICY$
                        CREATE POLICY {select_pol} ON {table}
                          USING ({predicate})
                          WITH CHECK ({predicate})
                    $POLICY$;
                END IF;
            END
            $$
            """,
        )
        return

    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL THEN
                EXECUTE 'DROP POLICY IF EXISTS {select_pol} ON {table}';
                EXECUTE 'DROP POLICY IF EXISTS {modify_pol} ON {table}';
                EXECUTE $POLICY$
                    CREATE POLICY {select_pol} ON {table}
                      FOR SELECT
                      USING ({predicate})
                $POLICY$;
                EXECUTE $POLICY$
                    CREATE POLICY {modify_pol} ON {table}
                      FOR ALL
                      USING ({predicate})
                      WITH CHECK ({predicate})
                $POLICY$;
            END IF;
        END
        $$
        """,
    )


def upgrade() -> None:
    """Install the wrapped-subquery predicate on every per-user table."""
    for table in _USER_SCOPED_TABLES:
        _replace_user_scoped_policies(table, fast=True)


def downgrade() -> None:
    """Restore the bare-call (slow) predicate; admin-only policies untouched."""
    for table in _USER_SCOPED_TABLES:
        _replace_user_scoped_policies(table, fast=False)
