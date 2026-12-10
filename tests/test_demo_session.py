"""Demo-only synthetic session creation.

These tests are synthetic and offline. They prove the demo endpoint issues the
standard session cookies, that the resulting identity can read seeded jobs, and
that demo write guards still block mutations. They also pin that non-demo modes
do not expose the endpoint and that logout revokes the session.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.auth import CSRF_COOKIE, CSRF_HEADER, SESSION_COOKIE
from app.config import DEFAULT_DATABASE_URL, Settings
from app.db import close_database, configure_database
from app.demo import DEMO_DISABLED_DETAIL
from app.main import create_app
from test_identity_db import postgres_database as postgres_database  # noqa: F401
from test_identity_db import upgrade_head

SECRET = "demo-session-test-secret-" + "d" * 32
POSTING: dict[str, Any] = {
    "synthetic": True,
    "source": "greenhouse",
    "source_job_id": "syn-demo-session-001",
    "url": "https://boards.example.test/demo/syn-demo-session-001",
    "title": "Synthetic Demo Session Engineer",
    "company": "Acme Synthetic Systems",
    "location": "Remote - Synthetic",
    "work_type": "remote",
    "description": "Synthetic public posting used only to seed the demo session tests.",
    "attribution": "Synthetic demo feed",
    "posted_at": "2026-11-20T09:00:00Z",
    "collected_at": "2026-12-08T09:00:00Z",
    "first_seen_at": "2026-12-08T09:00:00Z",
    "last_seen_at": "2026-12-08T09:00:00Z",
}


@pytest.fixture
async def demo_database(postgres_database: str) -> AsyncIterator[str]:
    await close_database()
    await upgrade_head(postgres_database)
    configure_database(postgres_database, runtime_role="hireex_app")
    try:
        yield postgres_database
    finally:
        await close_database()


def _seed_dir(tmp_path: Path) -> Path:
    seed = tmp_path / "seed"
    seed.mkdir(parents=True, exist_ok=True)
    (seed / "jobs.json").write_text(json.dumps([POSTING]), encoding="utf-8")
    return seed


def _settings(database_url: str, tmp_path: Path, *, demo: bool) -> Settings:
    seed = _seed_dir(tmp_path)
    return Settings(
        database_url=database_url or DEFAULT_DATABASE_URL,
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("demo.hireex.ai" if demo else "hireex.ai",),
        jwt_secret=SECRET,
        data_dir=tmp_path / "data",
        demo_mode=demo,
        demo_seed=seed if demo else None,
    )


def _client(app: Any, host: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=f"https://{host}"
    )


def _csrf(client: httpx.AsyncClient) -> dict[str, str]:
    return {CSRF_HEADER: client.cookies.get(CSRF_COOKIE)}


async def _seed_demo_job(tmp_path: Path) -> None:
    from app.db import session_scope
    from app.tables.jobs import upsert_posting
    from domain.jobs import JobPosting

    _seed_dir(tmp_path)
    payload = dict(POSTING)
    payload.pop("synthetic", None)
    payload["source"] = "demo-seed"
    payload.setdefault("attribution", "Synthetic demo feed")
    async with session_scope() as session:
        await upsert_posting(session, JobPosting.model_validate(payload))
        await session.flush()


async def _seed_user(url: str, email: str) -> UUID:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            row = (
                await connection.execute(
                    text(
                        "INSERT INTO users (email, role) VALUES (:email, 'member') "
                        "ON CONFLICT DO NOTHING RETURNING id"
                    ),
                    {"email": email},
                )
            ).scalar_one_or_none()
            if row is None:
                row = (
                    await connection.execute(
                        text("SELECT id FROM users WHERE email = :email"),
                        {"email": email},
                    )
                ).one()
                if not isinstance(row, UUID):
                    row = row.id
        return row
    finally:
        await engine.dispose()


async def test_demo_session_reads_seeded_jobs_blocks_writes_and_revokes(
    demo_database: str, tmp_path: Path
) -> None:
    url = demo_database
    await _seed_user(url, "private-user@example.test")
    await close_database()
    configure_database(url, runtime_role="hireex_app")
    try:
        await _seed_demo_job(tmp_path)
    finally:
        await close_database()
    configure_database(url, runtime_role="hireex_app")
    try:
        app = create_app(
            _settings(url, tmp_path, demo=True), require_web=False, data_dir=tmp_path / "data"
        )
        async with _client(app, "demo.hireex.ai") as client:
            created = await client.post("/api/demo/session")
            assert created.status_code == 200, created.text
            payload = created.json()
            assert payload["auth_mode"] == "authenticated"
            assert payload["role"] == "member"
            user_id = UUID(payload["id"])

            cookies = created.headers.get_list("set-cookie")
            session_cookie = next(line for line in cookies if line.startswith(f"{SESSION_COOKIE}="))
            csrf_cookie = next(line for line in cookies if line.startswith(f"{CSRF_COOKIE}="))
            assert "Secure" in session_cookie and "HttpOnly" in session_cookie
            assert "Path=/" in session_cookie and "SameSite=lax" in session_cookie
            assert "Secure" in csrf_cookie and "SameSite=lax" in csrf_cookie
            assert "HttpOnly" not in csrf_cookie

            account = await client.get("/api/account")
            assert account.status_code == 200
            assert UUID(account.json()["id"]) == user_id

            jobs = await client.get("/api/jobs")
            assert jobs.status_code == 200, jobs.text
            titles = [item.get("title") for item in jobs.json().get("items", [])]
            assert "Synthetic Demo Session Engineer" in titles

            blocked = await client.put("/api/settings", json={}, headers=_csrf(client))
            assert blocked.status_code == 403
            assert blocked.json()["detail"] == DEMO_DISABLED_DETAIL

            missing_csrf = await client.post("/api/auth/logout")
            assert missing_csrf.status_code == 403
            logged_out = await client.post("/api/auth/logout", headers=_csrf(client))
            assert logged_out.status_code == 200
            assert (await client.get("/api/account")).status_code == 401
    finally:
        await close_database()


async def test_demo_session_endpoint_is_not_exposed_in_default_mode(
    demo_database: str, tmp_path: Path
) -> None:
    url = demo_database
    app = create_app(
        _settings(url, tmp_path, demo=False), require_web=False, data_dir=tmp_path / "data"
    )
    async with _client(app, "hireex.ai") as client:
        response = await client.post("/api/demo/session")
        assert response.status_code == 404
        assert "demo" not in response.text.lower()


async def test_demo_sessions_are_tenant_isolated(
    demo_database: str, tmp_path: Path
) -> None:
    url = demo_database
    app = create_app(
        _settings(url, tmp_path, demo=True), require_web=False, data_dir=tmp_path / "data"
    )
    async with _client(app, "demo.hireex.ai") as first, _client(app, "demo.hireex.ai") as second:
        first_response = await first.post("/api/demo/session")
        second_response = await second.post("/api/demo/session")
        assert first_response.status_code == 200
        assert second_response.status_code == 200
        assert first_response.json()["id"] != second_response.json()["id"]
        assert (await first.get("/api/account")).status_code == 200
        assert (await second.get("/api/account")).status_code == 200


async def _admin_sql(url: str, statement: str, **parameters: object) -> list[Any]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(text(statement), parameters)
            return list(result) if result.returns_rows else []
    finally:
        await engine.dispose()


async def test_demo_reuses_live_identity_without_new_session(
    demo_database: str, tmp_path: Path
) -> None:
    app = create_app(_settings(demo_database, tmp_path, demo=True), require_web=False)
    async with _client(app, "demo.hireex.ai") as client:
        first = await client.post("/api/demo/session")
        assert first.status_code == 200
        user_id = UUID(first.json()["id"])
        token = client.cookies.get(SESSION_COOKIE)
        users_before_reuse = await _admin_sql(demo_database, "SELECT id FROM users")
        sessions_before_reuse = await _admin_sql(demo_database, "SELECT id FROM user_sessions")
        for _ in range(5):
            repeated = await client.post("/api/demo/session")
            assert repeated.status_code == 200
            assert repeated.json()["id"] == first.json()["id"]
            assert repeated.headers.get_list("set-cookie") == []
            assert client.cookies.get(SESSION_COOKIE) == token
    assert set(await _admin_sql(demo_database, "SELECT id FROM users")) == set(users_before_reuse)
    assert set(await _admin_sql(demo_database, "SELECT id FROM user_sessions")) == set(
        sessions_before_reuse
    )
    users = await _admin_sql(
        demo_database,
        "SELECT count(*) FROM users WHERE id = :id AND demo_expires_at IS NOT NULL",
        id=user_id,
    )
    sessions = await _admin_sql(
        demo_database, "SELECT count(*) FROM user_sessions WHERE user_id = :id", id=user_id
    )
    assert users[0][0] == sessions[0][0] == 1
    ttl = await _admin_sql(
        demo_database,
        "SELECT s.expires_at <= u.demo_expires_at FROM user_sessions s "
        "JOIN users u ON u.id = s.user_id WHERE u.id = :id",
        id=user_id,
    )
    assert ttl[0][0] is True


async def test_demo_expiry_reaps_only_marked_identities_and_their_sessions(
    demo_database: str, tmp_path: Path
) -> None:
    ordinary = await _admin_sql(
        demo_database, "INSERT INTO users (email, role) VALUES (NULL, 'member') RETURNING id"
    )
    app = create_app(_settings(demo_database, tmp_path, demo=True), require_web=False)
    async with _client(app, "demo.hireex.ai") as client:
        first = await client.post("/api/demo/session")
        old_id = UUID(first.json()["id"])
        await _admin_sql(
            demo_database,
            "UPDATE users SET demo_expires_at = CURRENT_TIMESTAMP - interval '1 second' "
            "WHERE id = :id",
            id=old_id,
        )
        assert (await client.get("/api/account")).status_code == 401
        replacement = await client.post("/api/demo/session")
        assert replacement.status_code == 200
        assert replacement.json()["id"] != str(old_id)
    rows = await _admin_sql(demo_database, "SELECT id FROM users")
    assert ordinary[0][0] in {row[0] for row in rows}
    assert old_id not in {row[0] for row in rows}
    sessions = await _admin_sql(
        demo_database, "SELECT count(*) FROM user_sessions WHERE user_id = :id", id=old_id
    )
    assert sessions[0][0] == 0


async def test_demo_global_capacity_refuses_new_identity_without_growth(
    demo_database: str, tmp_path: Path
) -> None:
    active_users = await _admin_sql(
        demo_database, "SELECT id FROM users WHERE demo_expires_at > CURRENT_TIMESTAMP"
    )
    assert len(active_users) <= 1000
    seeded = await _admin_sql(
        demo_database,
        "INSERT INTO users (role, demo_expires_at) "
        "SELECT 'member', CURRENT_TIMESTAMP + interval '1 hour' "
        "FROM generate_series(1, :remaining) RETURNING id",
        remaining=1000 - len(active_users),
    )
    try:
        at_capacity = set(active_users) | set(seeded)
        assert len(at_capacity) == 1000
        sessions_before = set(await _admin_sql(demo_database, "SELECT id FROM user_sessions"))
        app = create_app(_settings(demo_database, tmp_path, demo=True), require_web=False)
        async with _client(app, "demo.hireex.ai") as client:
            response = await client.post("/api/demo/session")
            assert response.status_code == 429
            assert response.headers["retry-after"] == "60"
            assert not response.headers.get_list("set-cookie")
        rows = await _admin_sql(
            demo_database, "SELECT id FROM users WHERE demo_expires_at IS NOT NULL"
        )
        assert len(rows) == 1000
        assert set(rows) == at_capacity
        # Reaping an expired identity may remove its sessions; refusing a new
        # visitor must never add one, including in a database shared by tests.
        sessions_after = set(await _admin_sql(demo_database, "SELECT id FROM user_sessions"))
        assert sessions_after <= sessions_before
    finally:
        if seeded:
            await _admin_sql(
                demo_database, "DELETE FROM users WHERE id = ANY(:ids)",
                ids=[row[0] for row in seeded],
            )
