"""MT-517 — RLS coverage for ``agent_signal_channels``, ``agent_health_snapshots``, ``email_outbox``.

The agent + email tables sat between the canonical
``_USER_SCOPED_TABLES`` and ``_ADMIN_ONLY_TABLES`` allowlists in
migration 0009 and ended up with ZERO RLS policies. This regression
pins the new migration so a future drop of ``agent_signal_channels``
from the allowlist trips here instead of silently leaking rows
cross-tenant when the app-side ``WHERE user_id`` filter is forgotten.

The tests are unit-level (no live DB required) — they parse the
migration module's allowlist tuples and SQL text and assert:

1. The migration revision string is unique on the chain.
2. Both agent tables sit on the per-user allowlist with the
   fail-closed predicate from 0009.
3. ``email_outbox`` sits on the admin-only allowlist (matching
   ``webhook_inbox`` already does).
4. No model with a ``user_id`` column is missing from one of the two
   allowlists across migrations 0013 / 0009 / 0007 — drift detector
   the ticket §Acceptance asks for, surfaced at CI time instead of
   coupling the FastAPI lifespan to live DB metadata.
"""

from __future__ import annotations

import importlib

_MT517_MOD = "core.db.migrations.versions.2026_04_27_0007_rls_agent_and_email_tables"
_RLS_FAILCLOSED_MOD = (
    "core.db.migrations.versions.2026_04_26_0009_rls_failclosed_predicate"
)
_RLS_ORIGINAL_MOD = "core.db.migrations.versions.2026_04_25_0013_rls_policies"


def test_mt517_migration_chains_off_0006() -> None:
    """The new migration must extend the linear chain off 0006."""
    mod = importlib.import_module(_MT517_MOD)
    assert mod.revision == "2026_04_27_0007"
    assert mod.down_revision == "2026_04_27_0006"


def test_agent_tables_on_user_scoped_allowlist() -> None:
    """Both agent tables must live on the per-user RLS allowlist."""
    mod = importlib.import_module(_MT517_MOD)
    assert "agent_signal_channels" in mod._USER_SCOPED_TABLES
    assert "agent_health_snapshots" in mod._USER_SCOPED_TABLES


def test_email_outbox_on_admin_only_allowlist() -> None:
    """``email_outbox`` must sit on the admin-only allowlist (TBD per-user surface)."""
    mod = importlib.import_module(_MT517_MOD)
    assert "email_outbox" in mod._ADMIN_ONLY_TABLES


def test_user_scoped_predicate_matches_failclosed_shape() -> None:
    """Predicate text must mirror 0009's COALESCE-fail-closed shape.

    A future regression that ships a permissive predicate (e.g. drops
    the ``IS NOT NULL AND <> ''`` guard) would let an unstamped
    pgbouncer connection see every tenant's rows; this static check
    pins the predicate text against drift.
    """
    import inspect

    mod = importlib.import_module(_MT517_MOD)
    src = inspect.getsource(mod)
    # Admin branch is COALESCE-fail-closed (matches 0009).
    assert "COALESCE(" in src
    assert "current_setting('app.current_user_is_admin', true)" in src
    # User-id branch requires the var to be NON-NULL and non-empty.
    assert "current_setting('app.current_user_id', true) IS NOT NULL" in src
    assert "current_setting('app.current_user_id', true) <> ''" in src
    # Both SELECT and ALL policies wired.
    assert "FOR SELECT" in src
    assert "FOR ALL" in src
    assert "WITH CHECK" in src


def test_no_user_id_table_unlisted_across_migrations() -> None:
    """Drift detector: every tenant-scoped table must appear on some allowlist.

    Walks ``core/db/models.py`` + ``core/agents/models.py`` for tables
    declaring a ``user_id`` column and asserts each is covered by ONE
    of the canonical RLS allowlists (0013 originals, 0009 expansion,
    or this MT-517 migration). A new model that adds ``user_id``
    without an RLS policy trips here at CI time.

    The check is intentionally additive: existing tables on the
    legacy 0013 list (``billing_accounts``, ``model_calls``, etc.)
    stay covered by their original migration; the assertion is
    "every user_id column has SOME RLS allowlist mention", not "every
    table is on this migration's list".
    """
    import inspect

    from core.agents import models as agent_models
    from core.db import models as db_models

    mt517 = importlib.import_module(_MT517_MOD)
    rls_0009 = importlib.import_module(_RLS_FAILCLOSED_MOD)
    rls_0013 = importlib.import_module(_RLS_ORIGINAL_MOD)

    covered = (
        set(mt517._USER_SCOPED_TABLES)
        | set(mt517._ADMIN_ONLY_TABLES)
        | set(rls_0009._USER_SCOPED_TABLES)
        | set(rls_0009._ADMIN_ONLY_TABLES)
        | set(rls_0013._USER_SCOPED_TABLES)
        | set(rls_0013._ADMIN_ONLY_TABLES)
    )

    # Tables intentionally NOT under RLS (shared corpus + free-text
    # search indexes). Documented in their respective migrations.
    excluded: frozenset[str] = frozenset(
        {
            "job_listings",
            "users",
            "alembic_version",
        }
    )

    seen_tables: set[str] = set()
    for module in (db_models, agent_models):
        for _name, obj in inspect.getmembers(module, inspect.isclass):
            tablename = getattr(obj, "__tablename__", None)
            if not isinstance(tablename, str):
                continue
            if tablename in excluded or tablename in seen_tables:
                continue
            # Probe the SQLModel column dict for a ``user_id`` column.
            columns = getattr(obj, "__table__", None)
            if columns is None:
                continue
            col_names = {c.name for c in columns.columns}
            if "user_id" not in col_names:
                continue
            seen_tables.add(tablename)
            assert tablename in covered, (
                f"MT-517: table ``{tablename}`` carries ``user_id`` but "
                f"is missing from every RLS allowlist — add it to one "
                f"of the canonical migrations or the excluded set"
            )


def test_policy_names_use_canonical_templates() -> None:
    """Policy names follow the same ``{table}_tenant_{select|modify}``
    + ``{table}_admin_{select|modify}`` templates 0009 / 0013 use.

    Naming drift would split the policy graph and break the operator's
    ``DROP POLICY IF EXISTS`` rollback path. The migration constructs
    names via ``f"{table}_tenant_select"`` etc., so we assert the
    template strings appear in the source.
    """
    import inspect

    mod = importlib.import_module(_MT517_MOD)
    src = inspect.getsource(mod)
    assert 'f"{table}_tenant_select"' in src
    assert 'f"{table}_tenant_modify"' in src
    assert 'f"{table}_admin_select"' in src
    assert 'f"{table}_admin_modify"' in src
