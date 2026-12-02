"""Tests for user data export, full server deletion, preferences, feedback, and Tavily opt-out.

Exercises the REAL FastAPI app factory (``build_app()``) without monkeypatching
``user_files_root`` so the exact production file-path resolution and disk
deletion paths are verified end-to-end.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
import shutil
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
from api.main import build_app
from core.db.models import User
from core.discovery.executor import execute_attempt
from core.discovery.models import (
    DiscoveryAttempt,
    DiscoveryAttemptEvent,
    DiscoverySchedule,
)
from core.discovery.service import enqueue_attempt
from core.settings.personalization import user_files_root

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _create_tables(sync_conn: Any) -> None:
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS users ("
            "id CHAR(32) PRIMARY KEY, "
            "email VARCHAR(320) NOT NULL UNIQUE, "
            "display_name VARCHAR(200), "
            "is_admin BOOLEAN NOT NULL DEFAULT 0, "
            "is_ultra_admin BOOLEAN NOT NULL DEFAULT 0, "
            "plan VARCHAR(32) NOT NULL DEFAULT 'free')"
        )
    )
    for ddl in (
        "CREATE TABLE IF NOT EXISTS user_settings (user_id CHAR(32) PRIMARY KEY, backend VARCHAR(32), model_default VARCHAR(200), openrouter_api_key VARCHAR(200), tavily_api_key VARCHAR(200))",
        "CREATE TABLE IF NOT EXISTS job_scores (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id CHAR(32) NOT NULL, job_id INTEGER NOT NULL, unified_score REAL)",
        "CREATE TABLE IF NOT EXISTS user_job_actions (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id CHAR(32) NOT NULL, job_id INTEGER NOT NULL, action VARCHAR(32))",
        "CREATE TABLE IF NOT EXISTS user_alert_entries (id CHAR(32) PRIMARY KEY, user_id CHAR(32) NOT NULL, title VARCHAR(200), created_at DATETIME)",
        "CREATE TABLE IF NOT EXISTS user_sessions (id CHAR(32) PRIMARY KEY, user_id CHAR(32) NOT NULL)",
        "CREATE TABLE IF NOT EXISTS model_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id CHAR(32) NOT NULL)",
        "CREATE TABLE IF NOT EXISTS score_reuse_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id CHAR(32) NOT NULL)",
        "CREATE TABLE IF NOT EXISTS wallet_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id CHAR(32) NOT NULL)",
        "CREATE TABLE IF NOT EXISTS agent_signal_channels (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id CHAR(32) NOT NULL)",
        "CREATE TABLE IF NOT EXISTS agent_health_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id CHAR(32) NOT NULL)",
        "CREATE TABLE IF NOT EXISTS agent_dead_letter (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id CHAR(32) NOT NULL)",
    ):
        sync_conn.execute(text(ddl))

    tables: list[Table] = [
        DiscoverySchedule.__table__,  # type: ignore[list-item]
        DiscoveryAttempt.__table__,  # type: ignore[list-item]
        DiscoveryAttemptEvent.__table__,  # type: ignore[list-item]
    ]
    SQLModel.metadata.create_all(sync_conn, tables=tables)


@pytest.fixture
async def db_env(
    tmp_path: Path,
) -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession]]]:
    db_file = tmp_path / "user_data_real_app.sqlite3"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(_create_tables)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield engine, maker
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
    user: User,
) -> Path:
    root = user_files_root(_REPO_ROOT, user.id)
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "candidate_profile.toml").write_text(
        f'name = "{user.email}"\n', encoding="utf-8"
    )
    (root / "cv.txt").write_text("Experience with Python", encoding="utf-8")

    async with maker() as s:
        uid = user.id.hex
        await s.execute(
            text(
                "INSERT INTO user_settings (user_id, backend, model_default, "
                "openrouter_api_key, tavily_api_key) "
                "VALUES (:uid, 'openrouter', 'test/model', 'sk-secret-key', 'tvly-secret')"
            ),
            {"uid": uid},
        )
        await s.execute(
            text("INSERT INTO job_scores (user_id, job_id, unified_score) VALUES (:uid, 42, 88.5)"),
            {"uid": uid},
        )
        await s.execute(
            text("INSERT INTO user_job_actions (user_id, job_id, action) VALUES (:uid, 42, 'applied')"),
            {"uid": uid},
        )
        await s.execute(
            text("INSERT INTO user_alert_entries (id, user_id, title) VALUES (:aid, :uid, 'New roles')"),
            {"aid": uuid4().hex, "uid": uid},
        )
        await s.execute(
            text("INSERT INTO user_sessions (id, user_id) VALUES (:sid, :uid)"),
            {"sid": uuid4().hex, "uid": uid},
        )
        for stmt in (
            "INSERT INTO model_calls (user_id) VALUES (:uid)",
            "INSERT INTO score_reuse_audit (user_id) VALUES (:uid)",
            "INSERT INTO wallet_ledger (user_id) VALUES (:uid)",
            "INSERT INTO agent_signal_channels (user_id) VALUES (:uid)",
            "INSERT INTO agent_health_snapshots (user_id) VALUES (:uid)",
            "INSERT INTO agent_dead_letter (user_id) VALUES (:uid)",
        ):
            await s.execute(text(stmt), {"uid": uid})
        await enqueue_attempt(s, user.id)
        await s.commit()
    return root


@asynccontextmanager
async def _real_app_client(
    maker: async_sessionmaker[AsyncSession],
    user: User,
) -> AsyncIterator[httpx.AsyncClient]:
    # Build a fresh real application instance via the real app factory (no mocked router).
    real_app = build_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    real_app.dependency_overrides[get_db] = _override_db
    real_app.dependency_overrides[get_current_user] = lambda: user
    try:
        transport = httpx.ASGITransport(app=real_app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client
    finally:
        real_app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_b7_1_real_app_export_and_delete_remove_files_and_all_user_tables(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    alice = await _insert_user(maker, "alice-real@example.com")
    bob = await _insert_user(maker, "bob-real@example.com")

    alice_root = await _seed_user_records(maker, alice)
    bob_root = await _seed_user_records(maker, bob)
    try:
        async with _real_app_client(maker, alice) as client:
            # Real app routes without monkeypatching user_files_root.
            pref_resp = await client.put(
                "/me/data/preferences",
                json={
                    "followed_companies": ["Kestrel Labs"],
                    "keywords": ["Python", "FastAPI"],
                    "enabled_sources": {"remoteok": True},
                },
            )
            assert pref_resp.status_code == 200
            assert (await client.get("/me/data/preferences")).json()["keywords"] == [
                "Python",
                "FastAPI",
            ]

            fb_resp = await client.post(
                "/me/data/feedback",
                json={
                    "posting_id": 42,
                    "role_title": "Staff Backend Engineer",
                    "note": "Too DevOps heavy",
                },
            )
            assert fb_resp.status_code == 200

            exp = await client.get("/me/data/export")
            assert exp.status_code == 200
            data = exp.json()
            assert "alice-real@example.com" in (data["profile_text"] or "")
            assert "cv.txt" in data["cv_and_files"]
            assert data["settings"]["openrouter_api_key_set"] is True
            assert "openrouter_api_key" not in data["settings"]
            assert len(data["alerts"]) == 1
            assert len(data["user_sessions"]) == 1
            assert len(data["model_calls"]) == 1
            assert len(data["wallet_ledger"]) == 1
            assert len(data["agent_health_snapshots"]) == 1

            bad_del = await client.request("DELETE", "/me/data", json={"confirm": "no"})
            assert bad_del.status_code == 400

            ok_del = await client.request("DELETE", "/me/data", json={"confirm": "DELETE"})
            assert ok_del.status_code == 200
            body = ok_del.json()
            assert body["deleted"] is True
            assert body["files_removed"] >= 3
            assert body["deleted_counts"]["user_alert_entries"] == 1
            assert body["deleted_counts"]["user_sessions"] == 1
            assert body["deleted_counts"]["model_calls"] == 1
            assert body["deleted_counts"]["score_reuse_audit"] == 1
            assert body["deleted_counts"]["wallet_ledger"] == 1
            assert body["deleted_counts"]["agent_signal_channels"] == 1
            assert body["deleted_counts"]["agent_health_snapshots"] == 1
            assert body["deleted_counts"]["agent_dead_letter"] == 1
            # Real CV and profile files on disk are actually removed.
            assert not alice_root.exists()

        # Bob's files and DB rows stay untouched.
        assert bob_root.exists()
        async with _real_app_client(maker, bob) as bob_client:
            bob_exp = (await bob_client.get("/me/data/export")).json()
            assert bob_exp["profile_text"] is not None
            assert len(bob_exp["alerts"]) == 1
    finally:
        for path in (alice_root, bob_root):
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)


@pytest.mark.asyncio
async def test_f7_4_worker_uses_persisted_user_keywords_and_companies_real_path(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, "prefs-real@example.com")
    root = user_files_root(_REPO_ROOT, user.id)
    try:
        async with _real_app_client(maker, user) as client:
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
    finally:
        if root.exists():
            shutil.rmtree(root, ignore_errors=True)


def test_f7_7_settings_store_sql_clears_tavily_key_on_empty_string() -> None:
    src = (_REPO_ROOT / "core" / "settings_store.py").read_text(encoding="utf-8")
    assert "WHEN :tavily_api_key = '' THEN NULL" in src
    assert "NULLIF(:tavily_api_key, '')" in src
