"""The baseline migration builds the whole schema on an empty database.

The DB-backed tests create a throw-away database next to the one named by
``HIREEX_TEST_DB_DSN`` (see ``tests/_db_guard.py``), run ``alembic`` in a
subprocess against it and drop it afterwards. They are skipped when no
test DSN is configured.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from core.db.models import SQLModel
from tests._db_guard import resolve_test_dsn

_REPO_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_ROLE = "app_user_login"
_APPEND_ONLY = {
    "admin_audit": {"SELECT", "INSERT"},
    "agent_audit_entries": {"SELECT", "INSERT"},
    "email_outbox": {"SELECT", "INSERT", "UPDATE"},
    "maintenance_run_log": {"SELECT", "INSERT"},
    "pricing_config_audit": {"SELECT", "INSERT"},
}
_DML = ("SELECT", "INSERT", "UPDATE", "DELETE")
_RLS_TABLES = {
    "admin_audit",
    "agent_health_snapshots",
    "agent_job_postings",
    "agent_signal_channels",
    "app_settings",
    "billing_accounts",
    "email_outbox",
    "entitlement_snapshots",
    "invoice_snapshots",
    "job_scores",
    "pricing_config",
    "pricing_config_audit",
    "score_reuse_audit",
    "subscription_snapshots",
    "user_sessions",
    "user_settings",
    "users",
}

pytestmark = pytest.mark.integration


def _script() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(_REPO_ROOT / "alembic.ini")))


def test_history_is_one_linear_chain_from_the_baseline() -> None:
    """The baseline is the only root, there is one head, and no merges."""
    script = _script()
    revisions = list(script.walk_revisions())
    assert script.get_bases() == ["baseline_0001"]
    assert len(script.get_heads()) == 1, script.get_heads()
    for rev in revisions:
        if rev.revision == "baseline_0001":
            assert rev.down_revision is None
        else:
            # A tuple here would be a merge revision; the chain stays linear.
            assert isinstance(rev.down_revision, str), rev.revision
    # Walking from the head reaches every revision exactly once.
    assert [r.revision for r in revisions][-1] == "baseline_0001"
    assert len({r.revision for r in revisions}) == len(revisions)


def _alembic(*args: str, url: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HIREEX_DATABASE__URL"] = url
    # env.py prefers the maintenance DSN when one is configured.
    env.pop("HIREEX_DATABASE__MAINTENANCE_URL", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-m", "alembic", *args],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


async def _admin_execute(dsn: str, sql: str) -> None:
    engine = create_async_engine(dsn, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(sql))
    finally:
        await engine.dispose()


@pytest.fixture(scope="module")
def empty_db_url() -> Iterator[str]:
    """Create an empty database on the test server; drop it afterwards."""
    dsn = resolve_test_dsn()
    if dsn is None:
        pytest.skip("set HIREEX_TEST_DB_DSN to an isolated test DB")
    name = f"hireex_test_baseline_{uuid4().hex[:8]}"
    asyncio.run(_admin_execute(dsn, f'CREATE DATABASE "{name}"'))
    try:
        yield make_url(dsn).set(database=name).render_as_string(hide_password=False)
    finally:
        asyncio.run(
            _admin_execute(dsn, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        )


async def _query(url: str, sql: str, **params: Any) -> list[Any]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            return list((await conn.execute(text(sql), params)).all())
    finally:
        await engine.dispose()


async def _columns_by_table(url: str) -> dict[str, set[str]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:

            def _reflect(sync_conn: Any) -> dict[str, set[str]]:
                insp = inspect(sync_conn)
                return {
                    t: {c["name"] for c in insp.get_columns(t, schema="public")}
                    for t in insp.get_table_names(schema="public")
                }

            return await conn.run_sync(_reflect)
    finally:
        await engine.dispose()


@pytest.fixture(scope="module")
def migrated_db_url(empty_db_url: str) -> str:
    """Run ``alembic upgrade head`` once on the empty database."""
    result = _alembic("upgrade", "head", url=empty_db_url)
    assert result.returncode == 0, (
        f"alembic upgrade head failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    return empty_db_url


async def test_upgrade_head_on_empty_database(migrated_db_url: str) -> None:
    rows = await _query(migrated_db_url, "SELECT version_num FROM alembic_version")
    assert [r[0] for r in rows] == _script().get_heads()


async def test_every_orm_table_and_column_exists(migrated_db_url: str) -> None:
    """The baseline creates every table and column in ``SQLModel.metadata``."""
    db = await _columns_by_table(migrated_db_url)
    missing_tables = sorted(set(SQLModel.metadata.tables) - set(db))
    assert not missing_tables, f"tables missing after upgrade: {missing_tables}"
    missing_columns = sorted(
        f"{name}.{column.name}"
        for name, table in SQLModel.metadata.tables.items()
        for column in table.columns
        if column.name not in db[name]
    )
    assert not missing_columns, f"columns missing after upgrade: {missing_columns}"


async def test_runtime_role_privileges(migrated_db_url: str) -> None:
    """The runtime role can use every application table and sequence."""
    tables = [
        r[0]
        for r in await _query(
            migrated_db_url,
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
            "AND tablename <> 'alembic_version'",
        )
    ]
    assert tables
    problems: list[str] = []
    for table in tables:
        expected = _APPEND_ONLY.get(table, set(_DML))
        for privilege in _DML:
            rows = await _query(
                migrated_db_url,
                "SELECT has_table_privilege(:role, :tbl, :priv)",
                role=_RUNTIME_ROLE,
                tbl=f"public.{table}",
                priv=privilege,
            )
            if rows[0][0] != (privilege in expected):
                problems.append(f"{table}:{privilege}={rows[0][0]}")
    assert not problems, problems

    rows = await _query(
        migrated_db_url,
        "SELECT has_table_privilege(:role, 'public.alembic_version', 'SELECT')",
        role=_RUNTIME_ROLE,
    )
    assert rows[0][0] is False

    rows = await _query(
        migrated_db_url,
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND CASE WHEN c.relkind = 'S' "
        "THEN NOT has_sequence_privilege(:role, c.oid, 'USAGE') ELSE false END",
        role=_RUNTIME_ROLE,
    )
    assert rows == []

    rows = await _query(
        migrated_db_url,
        "SELECT defaclobjtype::text FROM pg_default_acl a "
        "JOIN pg_namespace n ON n.oid = a.defaclnamespace "
        "WHERE n.nspname = 'public'",
    )
    # Default privileges for future sequences ('S') and tables ('r').
    assert sorted(r[0] for r in rows) == ["S", "r"]


async def test_row_level_security_policies(migrated_db_url: str) -> None:
    """RLS is enabled, with policies, on the user-scoped and admin-only tables."""
    rows = await _query(
        migrated_db_url,
        "SELECT c.relname, c.relrowsecurity, "
        "(SELECT count(*) FROM pg_policies p "
        " WHERE p.schemaname = 'public' AND p.tablename = c.relname) "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = 'r'",
    )
    enabled = {r[0] for r in rows if r[1]}
    # The baseline's tables; later revisions may add more RLS tables.
    assert enabled >= _RLS_TABLES, sorted(_RLS_TABLES - enabled)
    assert all(r[2] > 0 for r in rows if r[1]), "RLS enabled without a policy"
    # Kept from the previous history: the invitation tables keep their
    # policies but run with RLS off for the pre-login invitation flow.
    with_policies = {r[0] for r in rows if r[2] > 0}
    assert with_policies - enabled == {"approved_invitations", "pending_invitations"}


async def test_policies_read_session_vars_fail_closed(migrated_db_url: str) -> None:
    """Every policy reads the session vars with ``missing_ok`` set.

    An unset var then yields NULL (no row matches) instead of an error. The
    user id is never cast to ``uuid`` directly: ``''::uuid`` raises, so a
    cast needs ``NULLIF(..., '')``; comparing ``user_id::text`` with the
    setting needs nothing, since no uuid text equals ``''``.
    """
    rows = await _query(
        migrated_db_url,
        "SELECT tablename, policyname, "
        "coalesce(qual, '') || ' ' || coalesce(with_check, '') FROM pg_policies "
        "WHERE schemaname = 'public'",
    )
    assert rows
    problems: list[str] = []
    for table, policy, expr in rows:
        calls = expr.count("current_setting(")
        safe = expr.count("::text, true)")
        if calls == 0 or calls != safe:
            problems.append(f"{table}.{policy}")
        if "current_setting('app.current_user_id'::text, true))::uuid" in expr:
            problems.append(f"{table}.{policy}: user id cast to uuid without NULLIF")
    assert not problems, problems


async def test_downgrade_then_upgrade_again(migrated_db_url: str) -> None:
    down = _alembic("downgrade", "base", url=migrated_db_url)
    assert down.returncode == 0, down.stderr
    rows = await _query(
        migrated_db_url,
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'",
    )
    assert [r[0] for r in rows] == ["alembic_version"]
    up = _alembic("upgrade", "head", url=migrated_db_url)
    assert up.returncode == 0, up.stderr
