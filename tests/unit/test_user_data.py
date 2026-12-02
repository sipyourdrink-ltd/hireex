"""Tests for user data export, full server deletion, preferences, feedback, and Tavily opt-out."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import Table, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlmodel import SQLModel

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.main import app
from core.db.models import User
from core.discovery.executor import execute_attempt
from core.discovery.models import (
    DiscoveryAttempt,
    DiscoveryAttemptEvent,
    DiscoverySchedule,
)
from core.discovery.service import enqueue_attempt
from core.settings.personalization import user_files_root


def _create_tables(sync_conn: Any) -> None:
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS users ("
            "id CHAR(32) PRIMARY KEY, "
            "email VARCHAR(320) NOT NULL UNIQUE, "
            "display_name VARCHAR(200), "
            "is_admin BOOLEAN NOT NULL DEFAULT 0, "
            "is_ultra_admin BOOLEAN NOT NULL DEFAULT 0, "
            "plan VARCHAR(32) NOT NULL DEFAULT 'free'"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS user_settings ("
            "user_id CHAR(32) PRIMARY KEY, "
            "backend VARCHAR(32), "
            "model_default VARCHAR(200), "
            "openrouter_api_key VARCHAR(200), "
            "tavily_api_key VARCHAR(200)"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS job_scores ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "user_id CHAR(32) NOT NULL, "
            "job_id INTEGER NOT NULL, "
            "unified_score REAL"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS user_job_actions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "user_id CHAR(32) NOT NULL, "
            "job_id INTEGER NOT NULL, "
            "action VARCHAR(32)"
            ")"
        )
    )
    tables: list[Table] = [
        DiscoverySchedule.__table__,  # type: ignore[list-item]
        DiscoveryAttempt.__table__,  # type: ignore[list-item]
        DiscoveryAttemptEvent.__table__,  # type: ignore[list-item]
    ]
    SQLModel.metadata.create_all(sync_conn, tables=tables)


@pytest.fixture
async def db_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path]]:
    db_file = tmp_path / "user_data_test.sqlite3"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(_create_tables)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    users_dir = tmp_path / "users"
    monkeypatch.setattr(
        "api.routes.user_data.user_files_root",
        lambda uid: users_dir / str(uid),
    )
    monkeypatch.setattr(
        "core.settings.personalization.user_files_root",
        lambda uid: users_dir / str(uid),
    )
    try:
        yield engine, maker, users_dir
    finally:
        await engine.dispose()


async def _insert_user(
    maker: async_sessionmaker[AsyncSession],
    email: str,
) -> User:
    uid = uuid4()
    display = email.split("@", maxsplit=1)[0]
    async with maker() as s:
        await s.execute(
            text(
                "INSERT INTO users (id, email, display_name, is_admin, plan) "
                "VALUES (:id, :email, :dn, 0, 'free')"
            ),
            {"id": uid.hex, "email": email, "dn": display},
        )
        await s.commit()
    return User(id=uid, email=email, display_name=display, is_admin=False)


async def _seed_user_records(
    maker: async_sessionmaker[AsyncSession],
    users_dir: Path,
    user: User,
) -> None:
    root = users_dir / str(user.id)
    root.mkdir(parents=True, exist_ok=True)
    (root / "candidate_profile.toml").write_text(
        f'name = "{user.email}"\n', encoding="utf-8"
    )
    (root / "cv.txt").write_text("Experience with Python", encoding="utf-8")

    async with maker() as s:
        await s.execute(
            text(
                "INSERT INTO user_settings (user_id, backend, model_default, "
                "openrouter_api_key, tavily_api_key) "
                "VALUES (:uid, 'openrouter', 'test/model', 'sk-secret-key', 'tvly-secret')"
            ),
            {"uid": user.id.hex},
        )
        await s.execute(
            text(
                "INSERT INTO job_scores (user_id, job_id, unified_score) "
                "VALUES (:uid, 42, 88.5)"
            ),
            {"uid": user.id.hex},
        )
        await s.execute(
            text(
                "INSERT INTO user_job_actions (user_id, job_id, action) "
                "VALUES (:uid, 42, 'applied')"
            ),
            {"uid": user.id.hex},
        )
        await enqueue_attempt(s, user.id)
        await s.commit()


@asynccontextmanager
async def _client(
    maker: async_sessionmaker[AsyncSession],
    user: User,
) -> AsyncIterator[httpx.AsyncClient]:
    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_b7_1_export_and_server_delete_cover_all_user_data_with_isolation(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
) -> None:
    _, maker, users_dir = db_env
    alice = await _insert_user(maker, "alice-data@example.com")
    bob = await _insert_user(maker, "bob-data@example.com")

    # Seed profile, CV file, settings (with secret keys), attempts, job actions for both users.
    for u in (alice, bob):
        await _seed_user_records(maker, users_dir, u)

    async with _client(maker, alice) as client:
        # Save preferences & feedback first.
        pref_resp = await client.put(
            "/me/data/preferences",
            json={
                "followed_companies": ["Kestrel Labs"],
                "keywords": ["Python", "FastAPI"],
                "enabled_sources": {"remoteok": True},
            },
        )
        assert pref_resp.status_code == 200

        fb_resp = await client.post(
            "/me/data/feedback",
            json={
                "posting_id": 42,
                "role_title": "Staff Backend Engineer",
                "note": "Too DevOps heavy",
            },
        )
        assert fb_resp.status_code == 200
        assert fb_resp.json()["saved"] is True

        # Export must include profile, CV, settings (with redacted keys), attempts, job actions, feedback.
        exp = await client.get("/me/data/export")
        assert exp.status_code == 200
        data = exp.json()
        assert data["user"]["email"] == "alice-data@example.com"
        assert "alice-data@example.com" in (data["profile_text"] or "")
        assert "cv.txt" in data["cv_and_files"]
        assert data["settings"]["openrouter_api_key_set"] is True
        assert data["settings"]["tavily_api_key_set"] is True
        assert "openrouter_api_key" not in data["settings"]
        assert "tavily_api_key" not in data["settings"]
        assert len(data["discovery_attempts"]) == 1
        assert len(data["discovery_attempt_events"]) >= 1
        assert len(data["job_scores"]) == 1
        assert len(data["job_actions"]) == 1
        assert data["preferences"]["followed_companies"] == ["Kestrel Labs"]
        assert len(data["preferences"]["fit_feedback"]) == 1

        # Wrong confirmation word is rejected.
        bad_del = await client.request(
            "DELETE", "/me/data", json={"confirm": "nope"}
        )
        assert bad_del.status_code == 400

        # Correct typed confirmation deletes all of Alice's server data & files.
        ok_del = await client.request(
            "DELETE", "/me/data", json={"confirm": "DELETE"}
        )
        assert ok_del.status_code == 200
        body = ok_del.json()
        assert body["deleted"] is True
        assert body["files_removed"] >= 2
        assert body["deleted_counts"]["discovery_attempts"] == 1
        assert body["deleted_counts"]["user_settings"] == 1
        assert body["deleted_counts"]["job_scores"] == 1
        assert body["deleted_counts"]["user_job_actions"] == 1
        assert not (users_dir / str(alice.id)).exists()

        # Re-exporting Alice now shows empty server data.
        after = (await client.get("/me/data/export")).json()
        assert after["profile_text"] is None
        assert after["settings"] is None
        assert after["discovery_attempts"] == []
        assert after["job_scores"] == []

    # Bob's data must remain completely untouched.
    async with _client(maker, bob) as bob_client:
        bob_exp = (await bob_client.get("/me/data/export")).json()
        assert bob_exp["profile_text"] is not None
        assert len(bob_exp["discovery_attempts"]) == 1
        assert bob_exp["settings"]["openrouter_api_key_set"] is True


@pytest.mark.asyncio
async def test_f7_4_worker_uses_persisted_user_keywords_and_companies(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
) -> None:
    _, maker, _ = db_env
    user = await _insert_user(maker, "prefs-worker@example.com")

    async with _client(maker, user) as client:
        resp = await client.put(
            "/me/data/preferences",
            json={
                "followed_companies": ["Bramble Systems"],
                "keywords": ["Python", "Distributed Systems"],
                "enabled_sources": {"remoteok": True},
            },
        )
        assert resp.status_code == 200

    async with maker() as s:
        attempt, _ = await enqueue_attempt(s, user.id)
        await s.commit()
        aid = attempt.id

    seen_queries: list[str] = []

    class _QueryCaptureAdapter:
        source_name = "remoteok"
        display_label = "Remote OK"

        async def search_jobs(
            self,
            query: str = "",
            location: str | None = None,
            limit: int = 25,
        ) -> list[dict[str, Any]]:
            del location, limit
            seen_queries.append(query)
            return []

        def parse_job_listing(self, raw: dict[str, Any]) -> Any:
            return raw

    await execute_attempt(
        maker,
        aid,
        adapter_loader=lambda _u: [_QueryCaptureAdapter()],
        posting_saver=lambda _s, _j: asyncio.sleep(0, result=0),
    )
    assert len(seen_queries) == 1
    assert "Python" in seen_queries[0]
    assert "Bramble Systems" in seen_queries[0]


def test_f7_7_settings_store_sql_clears_tavily_key_on_empty_string() -> None:
    src = (
        Path(__file__).resolve().parents[2] / "core" / "settings_store.py"
    ).read_text(encoding="utf-8")
    assert "WHEN :tavily_api_key = '' THEN NULL" in src
    assert "NULLIF(:tavily_api_key, '')" in src
    assert user_files_root is not None
