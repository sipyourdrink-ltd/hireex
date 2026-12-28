from __future__ import annotations

import logging
import os
import secrets
import shutil
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.main import create_app, default_web_dist
from app.middleware import HostAllowlistMiddleware

PROJECT_ROOT = Path(__file__).resolve().parents[1]
POSTGRES_IMAGE = "postgres:17-bookworm"
POSTGRES_CONTAINER_PORT = 5432
TEST_DATABASE = "hireex_boot_test"
UI_MARKER = "hireex-ui-marker"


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
    database = make_url(url).database
    if not database or not database.endswith("_test"):
        raise ValueError(
            "HIREEX_TEST_DATABASE_URL database name must end with '_test'; "
            "refusing to modify a database that was not declared disposable"
        )


@pytest.fixture(scope="session")
def boot_postgres() -> Iterator[str]:
    provided = os.environ.get("HIREEX_TEST_DATABASE_URL")
    if provided:
        _assert_provided_database_is_disposable(provided)
        yield provided
        return

    if shutil.which("docker") is None:
        pytest.fail("docker is required to run the boot readiness tests")

    _ensure_image()
    name = f"hireex-boot-pg17-{uuid4().hex[:10]}"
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

    try:
        _wait_ready(name)
        port = _allocated_port(name)
        yield f"postgresql+asyncpg://postgres:{password}@127.0.0.1:{port}/{TEST_DATABASE}"
    finally:
        _remove_container(name)


async def _reset_schema(url: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await connection.execute(text("CREATE SCHEMA public"))
    finally:
        await engine.dispose()


@pytest.fixture
async def fresh_boot_database(boot_postgres: str) -> AsyncIterator[str]:
    await _reset_schema(boot_postgres)
    yield boot_postgres


def _make_web_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "web-out"
    dist.mkdir()
    (dist / "index.html").write_text(
        "<!doctype html><html><head><title>Hireex</title></head>"
        f'<body><main id="{UI_MARKER}">synthetic index fixture</main></body></html>',
        encoding="utf-8",
    )
    (dist / "mark.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8">'
        '<rect width="8" height="8" fill="currentColor"/></svg>',
        encoding="utf-8",
    )
    return dist


class OutboundGuard:
    """Record and refuse any TCP connection except the disposable PostgreSQL port."""

    def __init__(self, allowed_port: int) -> None:
        self._allowed_port = allowed_port
        self._saved_connect = socket.socket.connect
        self._saved_connect_ex = socket.socket.connect_ex
        self.violations: list[tuple[str, object]] = []
        self.allowed_connects = 0

    def _is_allowed(self, family: int, address: object) -> bool:
        if family == socket.AF_UNIX:
            return True
        if family not in {socket.AF_INET, socket.AF_INET6}:
            return False
        if not isinstance(address, tuple) or len(address) < 2:
            return False
        host, port = address[0], address[1]
        return host in {"127.0.0.1", "::1"} and port == self._allowed_port

    def __enter__(self) -> OutboundGuard:
        real_connect = self._saved_connect
        real_connect_ex = self._saved_connect_ex

        def guarded_connect(sock: socket.socket, address: object) -> None:
            if not self._is_allowed(sock.family, address):
                self.violations.append(("connect", address))
                raise PermissionError(f"outbound connection refused: {address!r}")
            self.allowed_connects += 1
            real_connect(sock, address)  # type: ignore[arg-type]

        def guarded_connect_ex(sock: socket.socket, address: object) -> int:
            if not self._is_allowed(sock.family, address):
                self.violations.append(("connect_ex", address))
                raise PermissionError(f"outbound connection refused: {address!r}")
            self.allowed_connects += 1
            return real_connect_ex(sock, address)  # type: ignore[arg-type]

        socket.socket.connect = guarded_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = guarded_connect_ex  # type: ignore[method-assign]
        return self

    def __exit__(self, *exc_info: object) -> None:
        socket.socket.connect = self._saved_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = self._saved_connect_ex  # type: ignore[method-assign]


def test_outbound_guard_refuses_other_destinations() -> None:
    guard = OutboundGuard(allowed_port=1)
    with guard, pytest.raises(PermissionError):
        socket.create_connection(("127.0.0.1", 2), timeout=0.1)
    assert guard.violations == [("connect", ("127.0.0.1", 2))]


def test_default_web_dist_is_this_repository_export() -> None:
    path = default_web_dist()
    assert path in {PROJECT_ROOT / "web" / "out", PROJECT_ROOT / "app" / "web-dist"}


async def test_duplicate_host_headers_are_rejected() -> None:
    received: list[object] = []

    async def downstream(scope: object, receive: object, send: object) -> None:
        received.append(scope)

    middleware = HostAllowlistMiddleware(downstream, allowed_hosts=("localhost",))
    messages: list[dict[str, object]] = []

    async def receive() -> dict[str, object]:
        return {"type": "http.request"}

    async def send(message: dict[str, object]) -> None:
        messages.append(message)

    scope = {
        "type": "http",
        "headers": [(b"host", b"localhost"), (b"host", b"localhost")],
    }
    await middleware(scope, receive, send)  # type: ignore[arg-type]
    assert received == []
    assert messages[0]["status"] == 400

    messages.clear()
    scope["headers"] = [(b"host", b"localhost")]
    await middleware(scope, receive, send)  # type: ignore[arg-type]
    assert received == [scope]
    assert messages == []


async def test_boot_is_host_safe_and_truthful(
    fresh_boot_database: str,
    tmp_path: Path,
) -> None:
    dist = _make_web_dist(tmp_path)
    app = create_app(Settings(database_url=fresh_boot_database), web_dist=dist)
    port = make_url(fresh_boot_database).port
    assert port is not None
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        setup = await client.get("/api/setup/status")
        assert setup.status_code == 200
        body = setup.json()
        assert body["first_run"] is True
        assert body["ready"] is False
        assert [source["id"] for source in body["sources"]] == [
            "greenhouse",
            "lever",
            "ashby",
            "remoteok",
            "smartrecruiters",
            "workable",
            "rippling",
        ]
        assert {s["id"] for s in body["sources"] if not s["available"]} == {
            "ashby",
            "smartrecruiters",
        }
        assert all(source["enabled"] is False for source in body["sources"])
        assert body["llm"] == {"configured": False, "provider": None, "model": None}
        assert [step["id"] for step in body["steps"]] == ["profile", "sources", "ai"]
        for step in body["steps"]:
            assert step["status"] == "pending"
            assert isinstance(step["required"], bool)
            assert step["title"]

        for host in (
            "localhost",
            "LOCALHOST",
            "localhost:8000",
            "127.0.0.1",
            "127.0.0.1:65535",
            "[::1]",
            "[::1]:8000",
        ):
            response = await client.get("/healthz", headers={"host": host})
            assert response.status_code == 200, host

        for host in (
            "evil.example",
            "evil.example:80",
            "",
            "localhost:abc",
            "localhost:99999",
            "localhost:80:80",
            "evil.example@localhost",
            "localhost,evil.example",
            "evil.example ",
            "[::1",
            "[::1]x",
            "[localhost]",
            "[::1]:x",
            "localhost.",
            "%6cocalhost",
            "::1",
            "-bad.example",
            "local host",
        ):
            response = await client.get("/healthz", headers={"host": host})
            assert response.status_code == 400, host
            assert response.text == "Invalid host header"
            assert "evil.example" not in response.text

        liveness = await client.get("/healthz")
        assert liveness.status_code == 200
        assert liveness.json() == {"status": "ok", "service": "hireex"}

        readiness = await client.get("/api/healthz")
        assert readiness.status_code == 503
        assert readiness.json()["status"] == "not_ready"
        assert readiness.json()["ready"] is False
        assert readiness.json()["checks"]["migrations"] is False
        assert readiness.json()["checks"]["static"] is True

        root_before = await client.get("/")
        assert root_before.status_code == 503
        assert UI_MARKER not in root_before.text

        with OutboundGuard(port) as guard:
            async with app.router.lifespan_context(app):
                ready = await client.get("/api/healthz")
                assert ready.status_code == 200
                assert ready.json() == {
                    "status": "ready",
                    "ready": True,
                    "build": {"version": _installed_version(), "sha": "dev"},
                    "checks": {
                        "migrations": True,
                        "database": True,
                        "static": True,
                        "static_required": True,
                        "demo_seed": True,
                    },
                }
                root_after = await client.get("/")
                assert root_after.status_code == 200
                assert UI_MARKER in root_after.text
                still_live = await client.get("/healthz")
                assert still_live.status_code == 200
                setup_after = await client.get("/api/setup/status")
                assert setup_after.json()["ready"] is True
                assert setup_after.json()["first_run"] is True
        assert guard.violations == []
        assert guard.allowed_connects >= 1


async def test_readiness_requires_migrations_before_serving(
    tmp_path: Path,
) -> None:
    dist = _make_web_dist(tmp_path)
    unreachable = "postgresql+asyncpg://postgres@127.0.0.1:1/hireex_boot_test"
    app = create_app(Settings(database_url=unreachable), web_dist=dist)
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
        app.router.lifespan_context(app),
    ):
        readiness = await client.get("/api/healthz")
        assert readiness.status_code == 503
        checks = readiness.json()["checks"]
        assert checks["migrations"] is False
        assert checks["database"] is False
        assert checks["static"] is True
        root = await client.get("/")
        assert root.status_code == 503
        assert UI_MARKER not in root.text


async def test_startup_survives_uninstalled_database_driver(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    dist = _make_web_dist(tmp_path)
    secret = "db-password-value-" + "d" * 32
    settings = Settings(
        database_url=(f"postgresql+psycopg://hireex:{secret}@127.0.0.1:1/hireex_boot_test")
    )
    app = create_app(settings, web_dist=dist)
    transport = httpx.ASGITransport(app=app)
    with caplog.at_level(logging.WARNING, logger="hireex.boot"):
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
            app.router.lifespan_context(app),
        ):
            readiness = await client.get("/api/healthz")
            assert readiness.status_code == 503
            checks = readiness.json()["checks"]
            assert checks["migrations"] is False
            assert checks["database"] is False
            assert checks["static"] is True
            root = await client.get("/")
            assert root.status_code == 503
            assert UI_MARKER not in root.text
            assert secret not in readiness.text
            assert "psycopg" not in readiness.text.lower()

    errors = " ".join(app.state.readiness.errors)
    assert errors
    assert secret not in errors
    assert "hireex:" not in errors
    assert secret not in caplog.text
    assert "hireex:" not in caplog.text


async def test_readiness_requires_verified_static_export(
    fresh_boot_database: str,
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing-export"
    app = create_app(Settings(database_url=fresh_boot_database), web_dist=missing)
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
        app.router.lifespan_context(app),
    ):
        readiness = await client.get("/api/healthz")
        assert readiness.status_code == 503
        checks = readiness.json()["checks"]
        assert checks["migrations"] is True
        assert checks["database"] is True
        assert checks["static"] is False
        assert checks["static_required"] is True
        root = await client.get("/")
        assert root.status_code == 503
        assert UI_MARKER not in root.text


async def test_api_only_mode_needs_no_static_export(fresh_boot_database: str) -> None:
    app = create_app(Settings(database_url=fresh_boot_database), require_web=False)
    assert app.state.web_dist is None
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
        app.router.lifespan_context(app),
    ):
        readiness = await client.get("/api/healthz")
        assert readiness.status_code == 200
        assert readiness.json()["checks"]["static_required"] is False
        root = await client.get("/")
        assert root.status_code == 404


async def test_api_only_mode_never_serves_explicit_static_export(
    fresh_boot_database: str,
    tmp_path: Path,
) -> None:
    dist = _make_web_dist(tmp_path)
    app = create_app(
        Settings(database_url=fresh_boot_database),
        web_dist=dist,
        require_web=False,
    )
    assert app.state.web_dist is None
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
        app.router.lifespan_context(app),
    ):
        readiness = await client.get("/api/healthz")
        assert readiness.status_code == 200
        assert readiness.json()["checks"]["static_required"] is False
        root = await client.get("/")
        assert root.status_code == 404
        assert UI_MARKER not in root.text


async def test_lifespan_releases_database_between_apps(fresh_boot_database: str) -> None:
    settings = Settings(database_url=fresh_boot_database)
    for _ in range(2):
        app = create_app(settings, require_web=False)
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
            app.router.lifespan_context(app),
        ):
            readiness = await client.get("/api/healthz")
            assert readiness.status_code == 200
            assert readiness.json()["checks"]["migrations"] is True
            assert readiness.json()["checks"]["database"] is True


def _build_meta() -> dict[str, str]:
    from app.main import build_metadata

    return build_metadata()


def _installed_version() -> str:
    # The release bump changes pyproject; the readiness payload must follow it.
    import importlib.metadata

    return importlib.metadata.version("hireex")


def test_health_build_metadata_dev_fallback() -> None:
    meta = _build_meta()
    assert meta["sha"] == "dev"
    assert meta["version"] == _installed_version()


def test_health_build_metadata_missing_package_is_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.metadata

    def missing_package(name: str) -> str:
        assert name == "hireex"
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing_package)
    assert _build_meta()["version"] == "dev"


def test_health_build_metadata_uses_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIREEX_BUILD_SHA", "a" * 40)
    assert _build_meta()["sha"] == "a" * 40
    monkeypatch.setenv("HIREEX_BUILD_SHA", "short")
    assert _build_meta()["sha"] == "short"
    monkeypatch.setenv("HIREEX_BUILD_SHA", "")
    assert _build_meta()["sha"] == "dev"


def test_dockerfile_and_ci_forward_sha() -> None:
    root = PROJECT_ROOT
    docker = (root / "Dockerfile").read_text()
    assert docker.count("ARG HIREEX_BUILD_SHA") == 2
    shared, api_and_runtime = docker.split("FROM python-app AS api\n", 1)
    python_app = shared.split("FROM ${PYTHON_IMAGE} AS python-app\n", 1)[1]
    assert python_app.startswith("ARG HIREEX_BUILD_SHA=dev\n")
    assert "HIREEX_BUILD_SHA=${HIREEX_BUILD_SHA:-dev}" in python_app
    assert "FROM python-app AS runtime\n" in api_and_runtime
    image = (root / ".github/workflows/image.yml").read_text()
    assert "${{ github.sha }}" in image and "HIREEX_BUILD_SHA" in image
    release = (root / ".github/workflows/release.yml").read_text()
    assert "${{ github.sha }}" in release and "HIREEX_BUILD_SHA" in release
