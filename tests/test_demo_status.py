"""Demo status discovery: read-only availability, never account creation.

The GET probe must tell an unauthenticated browser whether the explicit
synthetic demo entry exists without creating any account, returning PII, or
hinting at production data. In demo mode it answers ``available: true``; in
every other mode the endpoint does not exist (404, no ``demo`` in the body).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.db import close_database, configure_database
from app.main import create_app
from test_demo_session import _client, _settings, demo_database  # noqa: F401
from test_identity_db import postgres_database as postgres_database  # noqa: F401
from test_identity_db import upgrade_head


@pytest.fixture
async def status_database(postgres_database: str) -> AsyncIterator[str]:
    await close_database()
    await upgrade_head(postgres_database)
    configure_database(postgres_database, runtime_role="hireex_app")
    try:
        yield postgres_database
    finally:
        await close_database()


async def _user_count(database_url: str) -> int:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            return (await connection.execute(text("SELECT count(*) FROM users"))).scalar_one()
    finally:
        await engine.dispose()


async def test_demo_status_reports_available_only_in_demo_mode(
    status_database: str, tmp_path: Path
) -> None:
    app = create_app(
        _settings(status_database, tmp_path, demo=True),
        require_web=False,
        data_dir=tmp_path / "data",
    )
    before = await _user_count(status_database)
    async with _client(app, "demo.hireex.ai") as client:
        response = await client.get("/api/demo/status")
    assert response.status_code == 200, response.text
    assert response.json() == {"available": True}
    assert response.headers.get("cache-control") == "no-store"
    assert "set-cookie" not in response.headers
    assert await _user_count(status_database) == before


async def test_demo_status_never_creates_an_account_on_repeat_probes(
    status_database: str, tmp_path: Path
) -> None:
    app = create_app(
        _settings(status_database, tmp_path, demo=True),
        require_web=False,
        data_dir=tmp_path / "data",
    )
    before = await _user_count(status_database)
    async with _client(app, "demo.hireex.ai") as client:
        for _ in range(3):
            response = await client.get("/api/demo/status")
            assert response.status_code == 200
            assert response.json() == {"available": True}
    assert await _user_count(status_database) == before


async def test_demo_status_is_not_exposed_in_default_mode(
    status_database: str, tmp_path: Path
) -> None:
    app = create_app(
        _settings(status_database, tmp_path, demo=False),
        require_web=False,
        data_dir=tmp_path / "data",
    )
    async with _client(app, "hireex.ai") as client:
        response = await client.get("/api/demo/status")
    assert response.status_code == 404
    assert "demo" not in response.text.lower()


async def test_demo_status_is_not_exposed_in_local_mode(
    status_database: str, tmp_path: Path
) -> None:
    base = _settings(status_database, tmp_path, demo=False)
    settings = Settings(
        database_url=base.database_url,
        local_single_user=True,
        allow_remote=False,
        allowed_hosts=("127.0.0.1",),
        jwt_secret=base.jwt_secret,
        data_dir=base.data_dir,
        demo_mode=False,
    )
    app = create_app(settings, require_web=False, data_dir=tmp_path / "data")
    async with _client(app, "127.0.0.1") as client:
        response = await client.get("/api/demo/status")
    assert response.status_code == 404
    assert "demo" not in response.text.lower()
