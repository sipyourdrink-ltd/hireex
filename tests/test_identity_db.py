from __future__ import annotations

import asyncio
import atexit
import importlib
import logging
import os
import secrets
import shutil
import subprocess
import time
import zipfile
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.db import (
    close_database,
    configure_database,
    session_scope,
    set_current_user,
    upgrade_head,
)
from app.tables.identity import (
    User,
    UserSession,
    find_active_session_for_user,
    get_or_create_owner,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
POSTGRES_IMAGE = "postgres:17-bookworm"
POSTGRES_CONTAINER_PORT = 5432
TEST_DATABASE = "hireex_identity_test"
APP_ROLE = "hireex_app"


def _docker(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def _remove_container(name: str) -> None:
    # -v: a bare force-remove leaks the image's anonymous PGDATA volume.
    _docker("rm", "-f", "-v", name)


def _ensure_image() -> None:
    if _docker("image", "inspect", POSTGRES_IMAGE).returncode != 0:
        pulled = _docker("pull", POSTGRES_IMAGE)
        if pulled.returncode != 0:
            pytest.fail(f"could not pull {POSTGRES_IMAGE}: {pulled.stderr.strip()}")


def _wait_ready(name: str) -> None:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        ready = _docker(
            "exec",
            name,
            "pg_isready",
            "-h",
            "127.0.0.1",
            "-U",
            "postgres",
            "-d",
            TEST_DATABASE,
        )
        if ready.returncode == 0:
            return
        time.sleep(0.5)
    pytest.fail(f"PostgreSQL container {name} did not accept connections in time")


def _allocated_port(name: str) -> int:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        published = _docker("port", name, f"{POSTGRES_CONTAINER_PORT}/tcp")
        for line in published.stdout.splitlines():
            host, separator, port = line.strip().rpartition(":")
            if separator and host in {"127.0.0.1", "0.0.0.0"} and port.isdigit():
                return int(port)
        time.sleep(0.2)
    pytest.fail(f"PostgreSQL container {name} did not publish a loopback port")


def _assert_provided_database_is_disposable(url: str) -> None:
    if os.environ.get("HIREEX_TEST_ALLOW_DESTRUCTIVE") != "1":
        raise ValueError(
            "HIREEX_TEST_DATABASE_URL requires HIREEX_TEST_ALLOW_DESTRUCTIVE=1; "
            "refusing to modify a database that was not declared disposable"
        )
    try:
        database = make_url(url).database
    except Exception:
        raise ValueError(
            "HIREEX_TEST_DATABASE_URL must be a valid database URL; refusing to continue"
        ) from None
    if not database or not database.endswith("_test"):
        raise ValueError(
            "HIREEX_TEST_DATABASE_URL database name must end with '_test'; "
            "refusing to modify a database that was not declared disposable"
        )


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.parametrize("module_name", ["test_identity_db", "test_boot"])
def test_wait_ready_requires_tcp_listener_and_polls(
    module_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = importlib.import_module(module_name)
    calls: list[tuple[str, ...]] = []

    def fake_docker(*arguments: str) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        if "-h" not in arguments:
            return subprocess.CompletedProcess(arguments, 0)
        tcp_attempts = sum(1 for call in calls if "-h" in call)
        return subprocess.CompletedProcess(arguments, 0 if tcp_attempts >= 2 else 1)

    monkeypatch.setattr(module, "_docker", fake_docker)
    monkeypatch.setattr(module, "time", _FakeClock())

    module._wait_ready("fake-container")

    assert len(calls) == 2
    for call in calls:
        assert call[:4] == ("exec", "fake-container", "pg_isready", "-h")
        assert call[4] == "127.0.0.1"
        assert call[-2:] == ("-d", module.TEST_DATABASE)


@pytest.fixture(scope="session")
def postgres_database() -> Iterator[str]:
    provided = os.environ.get("HIREEX_TEST_DATABASE_URL")
    if provided:
        _assert_provided_database_is_disposable(provided)
        yield provided
        return

    if shutil.which("docker") is None:
        pytest.fail("docker is required to run the PostgreSQL identity tests")

    _ensure_image()
    name = f"hireex-identity-pg17-{uuid4().hex[:10]}"
    password = secrets.token_urlsafe(24)
    started = _docker(
        "run",
        "-d",
        "--rm",
        # PGDATA on tmpfs: the image VOLUME never creates an anonymous volume.
        "--tmpfs",
        "/var/lib/postgresql/data",
        "--name",
        name,
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "-e",
        f"POSTGRES_DB={TEST_DATABASE}",
        "-p",
        f"127.0.0.1::{POSTGRES_CONTAINER_PORT}",
        POSTGRES_IMAGE,
    )
    if started.returncode != 0:
        pytest.fail(f"could not start disposable PostgreSQL: {started.stderr.strip()}")

    atexit.register(_remove_container, name)
    try:
        _wait_ready(name)
        port = _allocated_port(name)
        yield f"postgresql+asyncpg://postgres:{password}@127.0.0.1:{port}/{TEST_DATABASE}"
    finally:
        _remove_container(name)
        atexit.unregister(_remove_container)


async def _reset_schema(url: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await connection.execute(text("CREATE SCHEMA public"))
    finally:
        await engine.dispose()


async def _prepare_database(url: str) -> None:
    await _reset_schema(url)
    await upgrade_head(url)


@pytest.fixture
async def identity_database(postgres_database: str) -> AsyncIterator[str]:
    await _prepare_database(postgres_database)
    configure_database(postgres_database)
    try:
        yield postgres_database
    finally:
        await close_database()


@asynccontextmanager
async def _app_role_session(url: str, user_id: UUID | None = None) -> AsyncIterator[AsyncSession]:
    """Session that impersonates the non-superuser application role under RLS."""

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
            if user_id is not None:
                await set_current_user(session, user_id)
            yield session
    finally:
        await engine.dispose()


async def _create_user() -> UUID:
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


def _sqlstate(error: BaseException) -> str | None:
    original = getattr(error, "orig", error)
    return getattr(original, "sqlstate", None)


def _downgrade_to_base(url: str) -> None:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.downgrade(config, "base")


def test_provided_database_url_requires_destructive_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HIREEX_TEST_ALLOW_DESTRUCTIVE", raising=False)
    with pytest.raises(ValueError, match="HIREEX_TEST_ALLOW_DESTRUCTIVE") as excinfo:
        _assert_provided_database_is_disposable(
            "postgresql+asyncpg://user:super-secret-value@127.0.0.1:5432/hireex_test"
        )
    assert "super-secret-value" not in str(excinfo.value)


def test_provided_database_url_must_name_a_test_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HIREEX_TEST_ALLOW_DESTRUCTIVE", "1")
    with pytest.raises(ValueError, match="_test") as excinfo:
        _assert_provided_database_is_disposable(
            "postgresql+asyncpg://user:super-secret-value@127.0.0.1:5432/hireex"
        )
    assert "super-secret-value" not in str(excinfo.value)
    _assert_provided_database_is_disposable(
        "postgresql+asyncpg://user:super-secret-value@127.0.0.1:5432/hireex_test"
    )


def test_provided_database_url_must_be_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIREEX_TEST_ALLOW_DESTRUCTIVE", "1")
    with pytest.raises(ValueError, match="valid database URL") as excinfo:
        _assert_provided_database_is_disposable("not-a-database-url")
    assert "not-a-database-url" not in str(excinfo.value)


async def test_owner_creation_is_concurrent_and_scoped(identity_database: str) -> None:
    url = identity_database
    barrier = asyncio.Barrier(2)

    async def create_owner() -> UUID:
        async with _app_role_session(url) as session:
            await barrier.wait()
            owner = await get_or_create_owner(session)
            return owner.id

    first_id, second_id = await asyncio.gather(create_owner(), create_owner())
    assert first_id == second_id

    async with _app_role_session(url) as session:
        owners = (await session.execute(select(User).where(User.is_owner.is_(True)))).scalars()
        assert len(owners.all()) == 1
        owner = await session.scalar(select(User).where(User.is_owner.is_(True)))
        assert owner is not None
        assert owner.id == first_id
    owner_id = first_id

    other_id = await _create_user()
    assert other_id != owner_id
    expires_at = datetime.now(UTC) + timedelta(hours=1)

    async with _app_role_session(url, owner_id) as session:
        session.add(UserSession(user_id=owner_id, token_hash="owner-token", expires_at=expires_at))

    async with _app_role_session(url, other_id) as session:
        session.add(UserSession(user_id=other_id, token_hash="other-token", expires_at=expires_at))

    async with _app_role_session(url, owner_id) as session:
        visible = (await session.execute(select(UserSession))).scalars().all()
        assert [row.token_hash for row in visible] == ["owner-token"]
        other_rows = await session.scalar(
            select(func.count()).select_from(UserSession).where(UserSession.user_id == other_id)
        )
        assert other_rows == 0

    async with _app_role_session(url, other_id) as session:
        visible = (await session.execute(select(UserSession))).scalars().all()
        assert [row.token_hash for row in visible] == ["other-token"]

    with pytest.raises(DBAPIError) as cross_user_insert:
        async with _app_role_session(url, owner_id) as session:
            session.add(
                UserSession(
                    user_id=other_id,
                    token_hash="forbidden-token",
                    expires_at=expires_at,
                )
            )
    assert _sqlstate(cross_user_insert.value) == "42501"

    async with _app_role_session(url, owner_id) as session:
        active = await find_active_session_for_user(session, "owner-token")
        assert active is not None
        assert active.is_active()
        await session.execute(
            update(UserSession)
            .where(UserSession.token_hash == "owner-token")
            .values(revoked_at=datetime.now(UTC))
        )

    async with _app_role_session(url, owner_id) as session:
        assert await find_active_session_for_user(session, "owner-token") is None

    async with session_scope() as session:
        revoked_at = await session.scalar(
            select(UserSession.revoked_at).where(UserSession.token_hash == "owner-token")
        )
    assert revoked_at is not None
    assert revoked_at.utcoffset() == timedelta(0)


async def test_unauthenticated_users_mutations_are_denied(identity_database: str) -> None:
    url = identity_database

    async with _app_role_session(url) as session:
        owner = await get_or_create_owner(session)
        owner_id = owner.id

    async with _app_role_session(url) as session:
        readable = await session.scalar(select(User).where(User.is_owner.is_(True)))
        assert readable is not None
        assert readable.id == owner_id

    for statement in (
        "UPDATE users SET is_owner = true WHERE id = :owner_id",
        "DELETE FROM users WHERE id = :owner_id",
    ):
        with pytest.raises(DBAPIError) as denied:
            async with _app_role_session(url) as session:
                await session.execute(text(statement), {"owner_id": str(owner_id)})
        assert _sqlstate(denied.value) == "42501"

    async with _app_role_session(url) as session:
        remaining = await session.scalar(select(func.count()).select_from(User))
        assert remaining == 1

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            policies = {
                (row[0], row[1])
                for row in (
                    await connection.execute(
                        text(
                            "SELECT policyname, cmd FROM pg_policies "
                            "WHERE schemaname = 'public' AND tablename = 'users'"
                        )
                    )
                ).all()
            }
            privileges = (
                await connection.execute(
                    text(
                        "SELECT has_table_privilege(:role, 'users', 'UPDATE'), "
                        "has_table_privilege(:role, 'users', 'DELETE')"
                    ),
                    {"role": APP_ROLE},
                )
            ).one()
    finally:
        await engine.dispose()

    assert policies == {
        ("users_bootstrap_read", "SELECT"),
        ("users_owner_insert", "INSERT"),
        ("users_admin_read", "SELECT"),
        ("users_login_lookup", "SELECT"),
        ("users_invitation_insert", "INSERT"),
        ("users_invitation_read", "SELECT"),
        ("users_expired_demo_delete", "DELETE"),
        ("users_erasure_owner", "ALL"),
    }
    assert privileges == (False, False)


async def test_demo_cleanup_keeps_direct_user_delete_denied(identity_database: str) -> None:
    now = datetime.now(UTC)
    async with session_scope() as session:
        expired = User(demo_expires_at=now - timedelta(seconds=1))
        live_demo = User(demo_expires_at=now + timedelta(hours=1))
        ordinary = User()
        session.add_all([expired, live_demo, ordinary])
        await session.flush()
        expired_id, live_id, ordinary_id = expired.id, live_demo.id, ordinary.id

    # Even a row matching the cleanup policy is not directly deletable by the
    # runtime role. Cleanup is available only through the bounded operation.
    with pytest.raises(DBAPIError) as denied:
        async with _app_role_session(identity_database, expired_id) as session:
            await session.execute(text("DELETE FROM users WHERE id = :id"), {"id": expired_id})
    assert _sqlstate(denied.value) == "42501"

    async with _app_role_session(identity_database) as session:
        created_id = await session.scalar(text("SELECT public.hireex_create_demo_user()"))
        assert created_id is not None
        assert await session.scalar(
            text("SELECT has_table_privilege(current_user, 'users', 'DELETE')")
        ) is False

    async with session_scope() as session:
        remaining = set((await session.execute(select(User.id))).scalars())
    assert remaining == {live_id, ordinary_id, created_id}


async def test_owner_upsert_waits_and_converges_under_rls(identity_database: str) -> None:
    url = identity_database
    first_engine = create_async_engine(url, poolclass=NullPool)
    second_engine = create_async_engine(url, poolclass=NullPool)
    monitor_engine = create_async_engine(url, poolclass=NullPool)
    first_session = AsyncSession(first_engine, expire_on_commit=False)
    second_session = AsyncSession(second_engine, expire_on_commit=False)
    try:
        await first_session.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
        first_owner = await get_or_create_owner(first_session)

        await second_session.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
        waiting = asyncio.create_task(get_or_create_owner(second_session))

        blocked = 0
        for _ in range(50):
            async with monitor_engine.connect() as connection:
                blocked = (
                    await connection.scalar(
                        text(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE wait_event_type = 'Lock' "
                            "AND query LIKE '%INSERT INTO users%'"
                        )
                    )
                    or 0
                )
            if blocked == 1:
                break
            assert not waiting.done()
            await asyncio.sleep(0.1)

        assert blocked == 1
        assert not waiting.done()

        await first_session.commit()
        second_owner = await asyncio.wait_for(waiting, timeout=10)
        await second_session.commit()
        assert second_owner.id == first_owner.id
    finally:
        await first_session.close()
        await second_session.close()
        await first_engine.dispose()
        await second_engine.dispose()
        await monitor_engine.dispose()


async def test_notification_retention_uses_application_role_and_preserves_other_users(
    identity_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db import Database
    from app.services import maintenance
    from app.tables.notifications import NotificationRow

    owner_id = await _create_user()
    other_id = await _create_user()
    now = datetime(2026, 12, 10, tzinfo=UTC)
    cutoff = now - timedelta(days=maintenance.RETENTION_WINDOWS["read_notifications_days"])
    old = cutoff - timedelta(days=1)
    recent = cutoff + timedelta(days=1)
    ids = [uuid4() for _ in range(6)]
    cases = [
        (owner_id, old, None),
        (owner_id, None, old),
        (owner_id, recent, None),
        (owner_id, cutoff, None),
        (owner_id, None, None),
        (other_id, old, None),
    ]
    async with session_scope() as session:
        for row_id, (user_id, read_at, dismissed_at) in zip(ids, cases, strict=True):
            session.add(
                NotificationRow(
                    id=row_id,
                    user_id=user_id,
                    topic="alerts",
                    title="Synthetic retention notification",
                    body="",
                    in_app=True,
                    delivery_state="delivered",
                    deliver_after=old,
                    email_state="not_requested",
                    created_at=old,
                    read_at=read_at,
                    dismissed_at=dismissed_at,
                )
            )

    runtime = Database(identity_database, runtime_role=APP_ROLE)
    monkeypatch.setattr(maintenance, "session_scope", runtime.session_scope)
    try:
        async with runtime.session_scope(user_id=owner_id) as session:
            assert await session.scalar(text("SELECT current_user")) == APP_ROLE
            assert await session.scalar(
                text("SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user")
            ) is False

        service = maintenance.MaintenanceService(tmp_path)
        first = await service.run(owner_id, now=now)
        assert first.errors == {}
        assert first.removed["read_notifications"] == 2
        second = await service.run(owner_id, now=now)
        assert second.errors == {}
        assert second.removed["read_notifications"] == 0

        async with _app_role_session(identity_database, owner_id) as session:
            other_delete = await session.execute(
                text("DELETE FROM notifications WHERE user_id = :other_id"),
                {"other_id": other_id},
            )
            assert other_delete.rowcount == 0
            assert await session.scalar(
                text("SELECT has_table_privilege(current_user, "
                     "'notification_preferences', 'DELETE')")
            ) is False
        async with _app_role_session(identity_database) as session:
            unscoped_delete = await session.execute(text("DELETE FROM notifications"))
            assert unscoped_delete.rowcount == 0
    finally:
        await runtime.close()

    async with session_scope() as session:
        remaining = set((await session.scalars(select(NotificationRow.id))).all())
    assert remaining == set(ids[2:])


async def test_configure_database_refuses_second_engine(identity_database: str) -> None:
    with pytest.raises(RuntimeError, match="already configured"):
        configure_database(identity_database)

    await close_database()
    configure_database(identity_database)


async def test_migration_keeps_existing_loggers_enabled(identity_database: str) -> None:
    probe = logging.getLogger("hireex.identity.logger_probe")
    probe.disabled = False

    await upgrade_head(identity_database)

    assert probe.disabled is False


async def test_expired_session_cannot_authenticate(identity_database: str) -> None:
    url = identity_database
    async with session_scope() as session:
        owner = await get_or_create_owner(session)
        owner_id = owner.id
        session.add(
            UserSession(
                user_id=owner_id,
                token_hash="expired-token",
                expires_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )

    async with _app_role_session(url, owner_id) as session:
        assert await find_active_session_for_user(session, "expired-token") is None


async def test_identity_timestamps_are_utc(identity_database: str) -> None:
    before = datetime.now(UTC)
    expires_at = before + timedelta(hours=2)

    async with session_scope() as session:
        owner = await get_or_create_owner(session)
        owner_id = owner.id
        session.add(UserSession(user_id=owner_id, token_hash="utc-token", expires_at=expires_at))

    async with session_scope() as session:
        stored_owner = await session.get(User, owner_id)
        stored_session = await session.scalar(
            select(UserSession).where(UserSession.token_hash == "utc-token")
        )

    assert stored_owner is not None
    assert stored_session is not None
    after = datetime.now(UTC)

    assert stored_owner.created_at.utcoffset() == timedelta(0)
    assert before - timedelta(seconds=5) <= stored_owner.created_at <= after
    assert stored_session.created_at.utcoffset() == timedelta(0)
    assert before - timedelta(seconds=5) <= stored_session.created_at <= after
    assert stored_session.expires_at.utcoffset() == timedelta(0)
    assert stored_session.expires_at == expires_at


async def test_migration_downgrade_and_upgrade_cycle(identity_database: str) -> None:
    url = identity_database

    async def describe_schema() -> tuple[set[str], dict[str, tuple[bool, bool]], set[str]]:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                tables = set(
                    (
                        await connection.execute(
                            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                        )
                    ).scalars()
                )
                rls_rows = (
                    await connection.execute(
                        text(
                            "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                            "FROM pg_class AS c "
                            "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
                            "WHERE n.nspname = 'public' "
                            "AND c.relname IN ('users', 'user_sessions')"
                        )
                    )
                ).all()
                policies = set(
                    (
                        await connection.execute(
                            text("SELECT policyname FROM pg_policies WHERE schemaname = 'public'")
                        )
                    ).scalars()
                )
        finally:
            await engine.dispose()
        return tables, {row[0]: (row[1], row[2]) for row in rls_rows}, policies

    tables, rls, policies = await describe_schema()
    assert {"users", "user_sessions"} <= tables
    assert rls == {"users": (True, True), "user_sessions": (True, True)}
    assert {"users_bootstrap_read", "users_owner_insert", "user_sessions_self"} <= policies

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            column_types = dict(
                (
                    await connection.execute(
                        text(
                            "SELECT column_name, data_type FROM information_schema.columns "
                            "WHERE table_schema = 'public' AND table_name = 'user_sessions' "
                            "AND column_name IN ('created_at', 'expires_at', 'revoked_at')"
                        )
                    )
                ).all()
            )
    finally:
        await engine.dispose()
    assert column_types == {
        "created_at": "timestamp with time zone",
        "expires_at": "timestamp with time zone",
        "revoked_at": "timestamp with time zone",
    }

    await asyncio.to_thread(_downgrade_to_base, url)
    tables, rls, policies = await describe_schema()
    assert "users" not in tables
    assert "user_sessions" not in tables
    assert rls == {}
    assert policies == set()

    await upgrade_head(url)
    tables, rls, policies = await describe_schema()
    assert {"users", "user_sessions"} <= tables
    assert rls == {"users": (True, True), "user_sessions": (True, True)}


async def test_installed_wheel_runs_migrations(postgres_database: str, tmp_path: Path) -> None:
    await _reset_schema(postgres_database)

    distribution = tmp_path / "dist"
    built = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(distribution)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert built.returncode == 0, built.stderr[-2000:]
    wheels = list(distribution.glob("*.whl"))
    assert len(wheels) == 1

    with zipfile.ZipFile(wheels[0]) as archive:
        names = set(archive.namelist())
    assert "app/alembic.ini" in names
    assert "app/migrations/env.py" in names
    assert "app/migrations/versions/0001_identity.py" in names
    assert "app/tables/base.py" in names
    assert not any(name.endswith(".pyc") for name in names)

    environment = tmp_path / "venv"
    created = subprocess.run(
        ["uv", "venv", str(environment)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert created.returncode == 0, created.stderr[-2000:]
    python = environment / "bin" / "python"
    installed = subprocess.run(
        ["uv", "pip", "install", "--python", str(python), "--offline", str(wheels[0])],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if (
        installed.returncode != 0
        and "No solution found" in installed.stderr
        and os.environ.get("HIREEX_REQUIRE_OFFLINE_WHEEL") != "1"
    ):
        pytest.skip(
            "installed-wheel offline resolution unavailable in this host cache; "
            "run with dependencies cached or set HIREEX_REQUIRE_OFFLINE_WHEEL=1 "
            "to require this check"
        )
    assert installed.returncode == 0, installed.stderr[-2000:]

    child_environment = os.environ.copy()
    child_environment.pop("PYTHONPATH", None)
    child_environment["HIREEX_INSTALLED_DATABASE_URL"] = postgres_database
    migrated = subprocess.run(
        [
            str(python),
            "-c",
            "import asyncio, os\n"
            "from app.db import upgrade_head\n"
            "asyncio.run(upgrade_head(os.environ['HIREEX_INSTALLED_DATABASE_URL']))",
        ],
        cwd=str(tmp_path),
        env=child_environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert migrated.returncode == 0, migrated.stderr[-2000:]

    engine = create_async_engine(postgres_database, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            tables = set(
                (
                    await connection.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                ).scalars()
            )
    finally:
        await engine.dispose()
    assert {"users", "user_sessions"} <= tables
