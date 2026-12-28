"""The purge as a Lite installation runs it: an owner that row security applies to.

The shared test database is owned by a superuser, which ignores row security.
These tests also provision a database the way deploy/lite/entrypoint.sh does.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app import purge_removed
from app.db import upgrade_head
from domain.sources.removed import ENV_VAR
from test_identity_db import _reset_schema
from test_identity_db import postgres_database as postgres_database


async def _run(url: str, *statements: str, autocommit: bool = False, **params: Any) -> list[Any]:
    """Run statements on one connection; return the rows of the last one."""

    engine = create_async_engine(
        url, poolclass=NullPool, **({"isolation_level": "AUTOCOMMIT"} if autocommit else {})
    )
    try:
        rows: list[Any] = []
        async with engine.begin() as connection:
            for statement in statements:
                result = await connection.execute(text(statement), params)
                rows = list(result.all()) if result.returns_rows else []
        return rows
    finally:
        await engine.dispose()


@asynccontextmanager
async def _database(superuser_url: str, owner: str) -> AsyncIterator[tuple[str, str]]:
    """Yield the purging role's URL and a superuser URL on the same database."""

    if owner == "superuser":
        await _reset_schema(superuser_url)
        await upgrade_head(superuser_url)
        yield superuser_url, superuser_url
        return
    role = f"hireex_lite_{uuid4().hex[:12]}"
    database = f"{role}_test"
    server = make_url(superuser_url)
    url = server.set(username=role, password="synthetic", database=database)
    admin = server.set(database=database).render_as_string(hide_password=False)
    await _run(
        superuser_url,
        f"CREATE ROLE {role} LOGIN CREATEDB CREATEROLE PASSWORD 'synthetic'",
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'hireex_app') "
        "THEN CREATE ROLE hireex_app NOLOGIN; END IF; END $$",
        f"GRANT hireex_app TO {role} WITH ADMIN OPTION, INHERIT TRUE, SET TRUE",
        autocommit=True,
    )
    await _run(superuser_url, f"CREATE DATABASE {database} OWNER {role}", autocommit=True)
    try:
        await upgrade_head(url.render_as_string(hide_password=False))
        yield url.render_as_string(hide_password=False), admin
    finally:
        await _run(superuser_url, f"DROP DATABASE {database} WITH (FORCE)", autocommit=True)
        await _run(superuser_url, f"DROP ROLE {role}", autocommit=True)


async def _posting(admin: str, company: str) -> UUID:
    rows = await _run(
        admin,
        "INSERT INTO job_postings (url, attribution, source, title, company, description, "
        "dedup_key, collected_at, first_seen_at, last_seen_at) VALUES "
        "('https://boards.greenhouse.io/' || :company || '/jobs/1', 'Greenhouse', "
        "'greenhouse', 'Engineer', :company, 'Synthetic role.', md5(:company) || md5(:company), "
        "now(), now(), now()) RETURNING id",
        company=company,
    )
    return UUID(str(rows[0][0]))


async def _workspace(admin: str, posting: UUID, *, owner: bool) -> UUID:
    """A user with a saved job and two notices that point at it."""

    rows = await _run(
        admin, "INSERT INTO users (is_owner) VALUES (:owner) RETURNING id", owner=owner
    )
    user = UUID(str(rows[0][0]))
    await _run(
        admin,
        "INSERT INTO user_job_states (user_id, posting_id, action, note) "
        "VALUES (:user, :posting, 'saved', 'synthetic note')",
        user=user,
        posting=posting,
    )
    link = (await _run(admin, "SELECT url FROM job_postings WHERE id = :id", id=posting))[0][0]
    for dedup_key, target in ((f"good_match:{posting}", None), (None, link)):
        await _run(
            admin,
            "INSERT INTO notifications (user_id, topic, title, body, link, in_app, "
            "delivery_state, deliver_after, email_state, dedup_key) VALUES "
            "(:user, 'alerts', 'synthetic', '', :link, true, 'delivered', now(), "
            "'not_requested', :dedup_key)",
            user=user,
            link=target,
            dedup_key=dedup_key,
        )
    return user


async def _count(admin: str, table: str) -> int:
    return int((await _run(admin, f"SELECT count(*) FROM {table}"))[0][0])


async def _security(admin: str) -> tuple[Sequence[Any], Sequence[Any], Sequence[Any]]:
    """Everything that decides what hireex_app may read or delete."""

    return (
        await _run(
            admin,
            "SELECT relname, relrowsecurity, relforcerowsecurity, relacl::text FROM pg_class "
            "WHERE relnamespace = 'public'::regnamespace AND relkind = 'r' ORDER BY relname",
        ),
        await _run(
            admin,
            "SELECT tablename, policyname, cmd, qual, with_check FROM pg_policies "
            "ORDER BY tablename, policyname",
        ),
        await _run(
            admin,
            "SELECT proname, prosecdef, proacl::text FROM pg_proc "
            "WHERE pronamespace = 'public'::regnamespace ORDER BY proname, oid",
        ),
    )


@pytest.mark.parametrize("owner", ["superuser", "lite"])
async def test_purge_reaches_every_workspace_and_counts_truthfully(
    postgres_database: str, monkeypatch: pytest.MonkeyPatch, owner: str
) -> None:
    async with _database(postgres_database, owner) as (url, admin):
        gone, kept = await _posting(admin, "acme"), await _posting(admin, "acme-labs")
        await _workspace(admin, gone, owner=True)
        other = await _workspace(admin, gone, owner=False)
        await _run(
            admin,
            "INSERT INTO user_job_states (user_id, posting_id, action) "
            "VALUES (:user, :posting, 'saved')",
            user=other,
            posting=kept,
        )
        before = await _security(admin)
        monkeypatch.setenv(ENV_VAR, "greenhouse:acme")

        counts = await purge_removed.purge(url)

        assert (counts["postings"], counts["user_job_states"], counts["notifications"]) == (1, 2, 4)
        assert await _count(admin, "job_postings") == 1
        assert await _count(admin, "user_job_states") == 1
        assert await _count(admin, "notifications") == 0
        # Row security, grants, policies and functions are exactly as before.
        assert await _security(admin) == before
        assert not any((await purge_removed.purge(url)).values())


async def test_purge_gives_the_application_role_no_way_into_other_workspaces(
    postgres_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _database(postgres_database, "lite") as (url, admin):
        gone = await _posting(admin, "acme")
        kept = await _posting(admin, "acme-labs")
        await _workspace(admin, kept, owner=True)
        monkeypatch.setenv(ENV_VAR, "greenhouse:acme")
        assert (await purge_removed.purge(url))["postings"] == 1
        assert gone != kept

        app = "SET LOCAL ROLE hireex_app"
        for table in ("notifications", "user_job_states"):
            assert (await _run(url, app, f"SELECT count(*) FROM {table}"))[0][0] == 0
            assert await _run(url, app, f"DELETE FROM {table} RETURNING 1") == []
            with pytest.raises(DBAPIError):
                await _run(url, app, f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        with pytest.raises(DBAPIError):
            await _run(url, app, "SET LOCAL row_security = off", "SELECT * FROM notifications")
        assert await _count(admin, "notifications") == 2


async def test_purge_that_cannot_read_every_table_deletes_nothing(
    postgres_database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async with _database(postgres_database, "lite") as (url, admin):
        await _workspace(admin, await _posting(admin, "acme"), owner=True)
        monkeypatch.setenv(ENV_VAR, "greenhouse:acme")
        # A role that may read and delete, but owns nothing: row security hides rows.
        reader = f"hireex_reader_{uuid4().hex[:12]}"
        await _run(
            admin,
            f"CREATE ROLE {reader} LOGIN PASSWORD 'synthetic'",
            f"GRANT SELECT, DELETE ON ALL TABLES IN SCHEMA public TO {reader}",
        )
        limited = make_url(url).set(username=reader, password="synthetic")
        try:
            with pytest.raises(DBAPIError):
                await purge_removed.purge(limited.render_as_string(hide_password=False))
            assert await _count(admin, "job_postings") == 1
            assert await _count(admin, "notifications") == 2
        finally:
            await _run(admin, f"DROP OWNED BY {reader}", f"DROP ROLE {reader}")
