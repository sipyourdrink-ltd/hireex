"""Account deletion leaves no trace of the address and no way to sign in.

Synthetic accounts against the migrated schema, running as the application role
under row-level security, exactly as a deployment does.

Each test runs twice. A superuser ignores row-level security inside ``SECURITY
DEFINER`` functions, so a schema it owns proves nothing about a real install,
where ``deploy/lite/entrypoint.sh`` migrates as a plain role.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.auth import CSRF_COOKIE, CSRF_HEADER
from app.config import Settings
from app.db import close_database, configure_database, session_scope, upgrade_head
from app.main import create_app
from app.profile_store import ProfileStore
from app.services.privacy import DELETE_CONFIRMATION, PrivacyService
from app.settings_store import SettingsStore
from test_identity_db import _prepare_database
from test_identity_db import postgres_database as postgres_database

EMAIL = "Leaving.Person@example.test"
OTHER = "staying.person@example.test"


# The application's URL for a database, mapped to the superuser's URL for it.
_SUPERUSER_URL: dict[str, str] = {}


async def _cluster(url: str, *statements: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            for statement in statements:
                await connection.exec_driver_sql(statement)
    finally:
        await engine.dispose()


@asynccontextmanager
async def _lite_database(superuser_url: str) -> AsyncIterator[str]:
    """A migrated database owned by a role provisioned as the Lite entrypoint does."""

    owner = f"hireex_lite_{uuid4().hex[:12]}"
    database = f"{owner}_test"
    server = make_url(superuser_url)
    app_url = server.set(username=owner, password="synthetic", database=database)
    admin_url = server.set(database=database)
    await _cluster(
        superuser_url,
        f"CREATE ROLE {owner} LOGIN CREATEDB CREATEROLE PASSWORD 'synthetic'",
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'hireex_app') "
        "THEN CREATE ROLE hireex_app NOLOGIN; END IF; END $$",
        f"GRANT hireex_app TO {owner} WITH ADMIN OPTION, INHERIT TRUE, SET TRUE",
        f"CREATE DATABASE {database} OWNER {owner}",
    )
    url = app_url.render_as_string(hide_password=False)
    try:
        await upgrade_head(url)
        _SUPERUSER_URL[url] = admin_url.render_as_string(hide_password=False)
        yield url
    finally:
        _SUPERUSER_URL.pop(url, None)
        await _cluster(
            superuser_url,
            f"DROP DATABASE {database} WITH (FORCE)",
            f"DROP ROLE {owner}",
        )


@asynccontextmanager
async def _superuser_database(superuser_url: str) -> AsyncIterator[str]:
    await _prepare_database(superuser_url)
    yield superuser_url


@pytest.fixture(params=["superuser-owner", "lite-owner"])
async def app_role_database(
    request: pytest.FixtureRequest, postgres_database: str
) -> AsyncIterator[str]:
    await close_database()
    provision = _lite_database if request.param == "lite-owner" else _superuser_database
    async with provision(postgres_database) as url:
        configure_database(url, runtime_role="hireex_app")
        try:
            yield url
        finally:
            await close_database()


async def _admin(url: str, statement: str, **params: Any) -> list[Any]:
    """Run one statement as the database superuser, bypassing row security."""

    engine = create_async_engine(_SUPERUSER_URL.get(url, url), poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(statement), params)
            return list(result.all()) if result.returns_rows else []
    finally:
        await engine.dispose()


async def _user(url: str, email: str | None, *, owner: bool = False) -> UUID:
    rows = await _admin(
        url,
        "INSERT INTO users (email, is_owner) VALUES (:email, :owner) RETURNING id",
        email=email,
        owner=owner,
    )
    return UUID(str(rows[0][0]))


async def _trail(url: str, user_id: UUID, email: str) -> None:
    """Every place an invited, signed-in account leaves a record."""

    lowered = email.lower()
    for statement in (
        "INSERT INTO invitations (email, token_hash, expires_at, accepted_at, "
        "accepted_user_id) VALUES (:email, :tag || 'a', now() + interval '1 day', "
        "now(), :user_id)",
        "INSERT INTO invitations (email, token_hash, expires_at) "
        "VALUES (:email, :tag || 'b', now() + interval '1 day')",
        "INSERT INTO user_login_tokens (user_id, token_hash, expires_at) "
        "VALUES (:user_id, :tag || 'c', now() + interval '1 hour')",
        "INSERT INTO user_sessions (user_id, token_hash, expires_at) "
        "VALUES (:user_id, :tag || 'd', now() + interval '1 day')",
        "INSERT INTO audit_events (action, detail) VALUES ('invitation.created', "
        "jsonb_build_object('email', cast(:email AS text), 'role', 'member'))",
        "INSERT INTO audit_events (action, target_user_id) "
        "VALUES ('user.restored', :user_id)",
        "INSERT INTO notification_preferences (user_id, email_address, topics) "
        "VALUES (:user_id, :email, '{}')",
    ):
        await _admin(url, statement, email=lowered, user_id=user_id, tag=str(user_id))
    run = await _admin(
        url,
        "INSERT INTO discovery_runs (user_id, status) VALUES (:user_id, 'completed') "
        "RETURNING id",
        user_id=user_id,
    )
    await _admin(
        url,
        "INSERT INTO run_events (run_id, user_id, sequence, kind, severity, details) "
        "VALUES (:run_id, :user_id, 1, 'created', 'info', '{}')",
        run_id=run[0][0],
        user_id=user_id,
    )


async def _rows_holding(url: str, needle: str) -> dict[str, int]:
    """Count rows in every table whose text contains ``needle``."""

    tables = await _admin(
        url, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
    )
    found: dict[str, int] = {}
    for (table,) in tables:
        rows = await _admin(
            url,
            f"SELECT count(*) FROM {table} AS row "
            "WHERE strpos(lower(row::text), lower(:needle)) > 0",
            needle=needle,
        )
        if rows[0][0]:
            found[table] = rows[0][0]
    return found


def _service(data_dir: Path) -> PrivacyService:
    return PrivacyService(data_dir, SettingsStore(data_dir), ProfileStore(data_dir))


async def test_no_table_holds_the_address_after_deletion(
    app_role_database: str, tmp_path: Path
) -> None:
    url = app_role_database
    user_id = await _user(url, EMAIL)
    other_id = await _user(url, OTHER)
    await _trail(url, user_id, EMAIL)
    await _trail(url, other_id, OTHER)

    result = await _service(tmp_path).delete(user_id, confirm=DELETE_CONFIRMATION)

    assert await _rows_holding(url, EMAIL) == {}
    assert result.deleted["users"] == 1
    assert result.deleted["invitations"] == 2
    assert result.deleted["user_login_tokens"] == 1
    assert result.deleted["user_sessions"] == 1
    assert result.deleted["run_events"] == 1
    assert result.deleted["discovery_runs"] == 1
    # What stays names the account only by its random id, and says why.
    assert set(result.retained) == {"audit_events", "privacy-audit.jsonl"}
    assert all(reason for reason in result.retained.values())
    assert set(await _rows_holding(url, str(user_id))) == {"audit_events"}
    # Another account keeps everything.
    assert set(await _rows_holding(url, OTHER)) == {
        "users",
        "invitations",
        "audit_events",
        "notification_preferences",
    }
    assert set(await _rows_holding(url, str(other_id))) >= {"run_events", "user_sessions"}


async def test_lite_owner_keeps_a_usable_row(
    app_role_database: str, tmp_path: Path
) -> None:
    url = app_role_database
    app = create_app(
        Settings(database_url=url, local_single_user=True),
        require_web=False,
        data_dir=tmp_path,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        before = (await client.get("/api/account")).json()["id"]
        deleted = await client.request(
            "DELETE", "/api/privacy/account", json={"confirm": DELETE_CONFIRMATION}
        )
        assert deleted.status_code == 200, deleted.text
        assert "users" in deleted.json()["retained"]
        after = await client.get("/api/account")
        assert after.status_code == 200, after.text
        assert after.json()["id"] == before


async def test_deleted_address_is_treated_like_an_unknown_one(
    app_role_database: str, tmp_path: Path
) -> None:
    url = app_role_database
    await _user(url, EMAIL)
    sent: list[str] = []

    async def mailer(*, to: str, subject: str, body: str) -> bool:
        sent.append(body)
        return True

    app = create_app(
        Settings(
            database_url=url,
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-erasure-tests",
        ),
        require_web=False,
        data_dir=tmp_path,
    )
    app.state.mailer = mailer
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://localhost"
    ) as client:

        async def request_link(email: str) -> tuple[int, Any]:
            response = await client.post(
                "/api/auth/magic-link/request", json={"email": email}
            )
            return response.status_code, response.json()

        assert await request_link(EMAIL) == (202, {"status": "accepted"})
        link_token = sent[-1].rsplit("token=", 1)[1]
        signed_in = await client.post(
            "/api/auth/magic-link/consume", json={"token": link_token}
        )
        assert signed_in.status_code == 200, signed_in.text
        await request_link(EMAIL)
        unused_token = sent[-1].rsplit("token=", 1)[1]

        deleted = await client.request(
            "DELETE",
            "/api/privacy/account",
            json={"confirm": DELETE_CONFIRMATION},
            headers={CSRF_HEADER: client.cookies.get(CSRF_COOKIE)},
        )
        assert deleted.status_code == 200, deleted.text
        assert (await client.get("/api/account")).status_code == 401

        mails = len(sent)
        unknown = await request_link("nobody@example.test")
        assert await request_link(EMAIL) == unknown
        assert len(sent) == mails
        stale = await client.post(
            "/api/auth/magic-link/consume", json={"token": unused_token}
        )
        assert stale.status_code == 401
    assert await _rows_holding(url, EMAIL) == {}


async def test_application_role_cannot_delete_append_only_rows(
    app_role_database: str,
) -> None:
    url = app_role_database
    user_id = await _user(url, EMAIL)
    await _trail(url, user_id, EMAIL)
    with pytest.raises(Exception, match="permission denied"):
        async with session_scope(user_id=user_id) as session:
            await session.execute(text("SELECT set_config('app.erasure', '1', true)"))
            await session.execute(text("DELETE FROM run_events"))
    with pytest.raises(Exception, match="append-only"):
        await _admin(url, "DELETE FROM run_events")


async def test_admin_purge_removes_the_address_too(app_role_database: str) -> None:
    from app.services.admin import purge_user, set_user_state
    from app.tables.identity import User

    url = app_role_database
    owner_id = await _user(url, "owner@example.test", owner=True)
    user_id = await _user(url, EMAIL)
    await _trail(url, user_id, EMAIL)
    async with session_scope(user_id=owner_id) as session:
        actor = await session.get(User, owner_id)
    assert actor is not None

    await set_user_state(actor, user_id, "deleted")
    await purge_user(actor, user_id)

    assert await _rows_holding(url, EMAIL) == {}


async def test_application_role_gains_nothing_from_the_erasure_flag(
    app_role_database: str,
) -> None:
    url = app_role_database
    user_id = await _user(url, EMAIL)
    other_id = await _user(url, OTHER)
    await _trail(url, other_id, OTHER)
    before = await _rows_holding(url, str(other_id))

    async def as_application(statement: str) -> int:
        async with session_scope(user_id=user_id) as session:
            await session.execute(text("SELECT set_config('app.erasure', '1', true)"))
            result = await session.execute(text(statement))
            return len(result.all())

    for table in (
        "users",
        "user_login_tokens",
        "user_sessions",
        "discovery_runs",
        "run_events",
        "notification_preferences",
        "invitations",
        "audit_events",
    ):
        column = {"users": "id", "audit_events": "target_user_id"}.get(table, "user_id")
        if table == "invitations":
            column = "accepted_user_id"
        where = f"WHERE {column} = '{other_id}'"
        # Reading may be allowed by an older policy (sign-in looks tokens up
        # before anyone is signed in); the flag must add nothing to it.
        async with session_scope(user_id=user_id) as session:
            without = len((await session.execute(text(f"SELECT 1 FROM {table} {where}"))).all())
        assert await as_application(f"SELECT 1 FROM {table} {where}") == without, table
        try:
            deleted = await as_application(f"DELETE FROM {table} {where} RETURNING 1")
        except Exception as error:  # noqa: BLE001
            assert "permission denied" in str(error), table
        else:
            assert deleted == 0, table
    assert await _rows_holding(url, str(other_id)) == before


async def test_erasure_policies_are_granted_to_the_schema_owner_only(
    app_role_database: str,
) -> None:
    rows = await _admin(
        app_role_database,
        "SELECT p.tablename, p.roles::text[], p.qual, p.with_check, t.tableowner "
        "FROM pg_policies p JOIN pg_tables t USING (schemaname, tablename) "
        "WHERE p.schemaname = 'public' AND p.policyname LIKE '%\\_erasure\\_owner'",
    )
    assert {"users", "user_settings", "user_profiles", "user_job_states"} <= {r[0] for r in rows}
    for table, roles, using, check, owner in rows:
        assert roles == [owner], table
        assert owner != "hireex_app", table
        assert "app.erasure" in using and "app.erasure" in check, table
