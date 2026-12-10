"""The migrations under ``core/db/migrations`` build the whole schema.

The DB-backed tests create a throw-away database next to the one named by
``HIREEX_TEST_DB_DSN`` (see ``tests/_db_guard.py``), run ``alembic`` in a
subprocess against it and drop it afterwards. They are skipped when no
test DSN is configured.

The repository's ``alembic.ini`` names another migration directory, so the
tests run with a copy of it whose ``script_location`` is this chain.
"""

from __future__ import annotations

import asyncio
import atexit
from collections.abc import Iterator
import functools
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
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
_SCRIPT_LOCATION = _REPO_ROOT / "core" / "db" / "migrations"
_RUNTIME_ROLE = "app_user_login"
_APPEND_ONLY = {
    "admin_audit": {"SELECT", "INSERT"},
    "agent_audit_entries": {"SELECT", "INSERT"},
    "email_outbox": {"SELECT", "INSERT", "UPDATE"},
    "maintenance_run_log": {"SELECT", "INSERT"},
}
_DML = ("SELECT", "INSERT", "UPDATE", "DELETE")
_RLS_TABLES = {
    "admin_audit",
    "agent_health_snapshots",
    "agent_job_postings",
    "agent_signal_channels",
    "app_settings",
    "email_outbox",
    "job_scores",
    "score_reuse_audit",
    "user_sessions",
    "user_settings",
    "users",
}

# Revision that drops the billing tables and the plan columns of ``users``.
_DROP_BILLING = "2026_12_10_0001"

pytestmark = pytest.mark.integration


@functools.cache
def _ini() -> str:
    """Path of a copy of ``alembic.ini`` that points at ``_SCRIPT_LOCATION``."""
    source = (_REPO_ROOT / "alembic.ini").read_text(encoding="utf-8")
    content, replaced = re.subn(
        r"(?m)^script_location\s*=.*$",
        lambda _match: f"script_location = {_SCRIPT_LOCATION}",
        source,
    )
    assert replaced == 1
    directory = Path(tempfile.mkdtemp(prefix="hireex-alembic-"))
    atexit.register(shutil.rmtree, directory, ignore_errors=True)
    path = directory / "alembic.ini"
    path.write_text(content, encoding="utf-8")
    return str(path)


def _script() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(_ini()))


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
        [sys.executable, "-m", "alembic", "-c", _ini(), *args],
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


class _Dropped:
    """What the drop revision removes, read from the revision module."""

    def __init__(self) -> None:
        revision = _script().get_revision(_DROP_BILLING)
        assert revision is not None
        module = revision.module
        self.parent = str(revision.down_revision)
        self.tables: set[str] = set(module._TABLES)
        self.user_columns: set[str] = {name for name, _ in module._USER_COLUMNS}
        self.user_indexes: set[str] = set(module._USER_INDEXES)
        self.append_only: dict[str, str] = dict(module._NARROW_GRANTS)


def test_drop_billing_revision_is_the_head_and_lists_what_it_drops() -> None:
    dropped = _Dropped()
    assert _script().get_heads() == [_DROP_BILLING]
    assert len(dropped.tables) == 9
    assert len(dropped.user_columns) == 8
    assert "plan" in dropped.user_columns
    assert "webhook_inbox" not in dropped.tables
    assert len(dropped.user_indexes) == 3


async def _user_plan_objects(url: str, dropped: _Dropped) -> set[str]:
    """Names of the plan constraint and plan indexes present on ``users``."""
    rows = await _query(
        url,
        "SELECT conname FROM pg_constraint WHERE conname = 'ck_users_plan_slug' "
        "UNION ALL SELECT indexname FROM pg_indexes "
        "WHERE schemaname = 'public' AND tablename = 'users'",
    )
    return {r[0] for r in rows} & (dropped.user_indexes | {"ck_users_plan_slug"})


async def test_billing_schema_is_absent_at_head(migrated_db_url: str) -> None:
    """No billing table, plan column, plan constraint or plan index remains."""
    dropped = _Dropped()
    db = await _columns_by_table(migrated_db_url)
    assert not dropped.tables & set(db), sorted(dropped.tables & set(db))
    assert not dropped.user_columns & db["users"]
    assert await _user_plan_objects(migrated_db_url, dropped) == set()
    # The mail delivery webhook keeps its inbox table.
    assert {"provider", "event_id", "processor_slug"} <= db["webhook_inbox"]


async def test_drop_billing_revision_round_trip(migrated_db_url: str) -> None:
    """The drop revision's downgrade restores the baseline shape, empty."""
    dropped = _Dropped()
    down = _alembic("downgrade", dropped.parent, url=migrated_db_url)
    assert down.returncode == 0, down.stderr

    db = await _columns_by_table(migrated_db_url)
    assert dropped.tables <= set(db), sorted(dropped.tables - set(db))
    assert dropped.user_columns <= db["users"]
    assert await _user_plan_objects(migrated_db_url, dropped) == (
        dropped.user_indexes | {"ck_users_plan_slug"}
    )

    rows = await _query(
        migrated_db_url,
        "SELECT c.relname, c.relrowsecurity, "
        "(SELECT count(*) FROM pg_policies p "
        " WHERE p.schemaname = 'public' AND p.tablename = c.relname) "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = 'r'",
    )
    restored = {r[0]: (r[1], r[2]) for r in rows if r[0] in dropped.tables}
    # Six of the nine tables carry row-level security, two policies each;
    # RLS is never enabled without a policy.
    assert sorted(restored.values()) == [(False, 0)] * 3 + [(True, 2)] * 6, restored

    problems: list[str] = []
    assert len(dropped.append_only) == 1
    for table in sorted(dropped.tables):
        expected_dml = (
            {"SELECT", "INSERT"} if table in dropped.append_only else set(_DML)
        )
        for privilege in _DML:
            granted = await _query(
                migrated_db_url,
                "SELECT has_table_privilege(:role, :tbl, :priv)",
                role=_RUNTIME_ROLE,
                tbl=f"public.{table}",
                priv=privilege,
            )
            if granted[0][0] != (privilege in expected_dml):
                problems.append(f"{table}:{privilege}={granted[0][0]}")
    assert not problems, problems

    # Only the baseline seed rows come back: three plans and one processor.
    row_counts: list[int] = []
    for table in sorted(dropped.tables):
        counted = await _query(
            migrated_db_url,
            f"SELECT count(*) FROM public.{table}",  # noqa: S608 - names from the revision
        )
        row_counts.append(int(counted[0][0]))
    assert sorted(row_counts) == [0, 0, 0, 0, 0, 0, 0, 1, 3]

    up = _alembic("upgrade", "head", url=migrated_db_url)
    assert up.returncode == 0, up.stderr
    db = await _columns_by_table(migrated_db_url)
    assert not dropped.tables & set(db)
    assert not dropped.user_columns & db["users"]
    assert await _user_plan_objects(migrated_db_url, dropped) == set()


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
