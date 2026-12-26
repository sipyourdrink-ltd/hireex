from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

import app.settings_store as settings_store_module
from app.config import Settings, load_settings
from app.db import Database, session_scope, set_current_user, upgrade_head
from app.main import create_app
from app.services.source_sync import PostgresSourceSync
from app.settings_store import (
    SettingsPatch,
    SettingsStore,
    UnsafeSettingsPath,
    UserSettings,
    WorkspacePreferences,
    apply_patch,
)
from app.tables.settings import UserSettingsRow
from domain.sources.registry import (
    AdapterEntry,
    adapter_names,
    get_adapter,
    list_adapters,
    register_adapter,
    unregister_adapter,
)
from test_boot import boot_postgres as boot_postgres
from test_boot import fresh_boot_database as fresh_boot_database
from test_identity_db import APP_ROLE, _app_role_session, _create_user, _sqlstate
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ALL_SOURCES_OFF = {entry.name: entry.enabled_by_default for entry in list_adapters()}
SETTINGS_FIELDS = {
    "sources",
    "source_boards",
    "dedup_threshold",
    "followed_companies",
    "followed_keywords",
    "blocked_companies",
    "auto_pipeline",
    "score_limit",
    "onboarding",
    "saved_views",
    "experience_mode",
}

_ORIGINAL_SESSION_SCOPE = settings_store_module.session_scope
_thread_local = threading.local()


def _thread_aware_session_scope(*, user_id: UUID) -> object:
    database = getattr(_thread_local, "database", None)
    if database is None:
        return _ORIGINAL_SESSION_SCOPE(user_id=user_id)
    return database.session_scope(user_id=user_id)


def _update_in_thread(
    store: SettingsStore,
    user_id: UUID,
    patch: SettingsPatch,
    url: str,
    results: list[UserSettings],
    errors: list[BaseException],
) -> threading.Thread:
    def target() -> None:
        database = Database(url)
        _thread_local.database = database

        async def run() -> None:
            try:
                results.append(await store.update(user_id, patch))
            except BaseException as error:
                errors.append(error)
            finally:
                await database.close()

        try:
            asyncio.run(run())
        finally:
            _thread_local.database = None

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


@pytest.fixture
async def settings_database(identity_database: str) -> AsyncIterator[str]:
    engine = create_async_engine(identity_database, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_settings TO {APP_ROLE}")
            )
    finally:
        await engine.dispose()
    yield identity_database


def _mirror_path(data_dir: Path, user_id: UUID) -> Path:
    return data_dir / str(user_id) / "settings.json"


def test_partial_board_patch_preserves_other_registered_boards() -> None:
    entry = AdapterEntry(
        name="zz_patch_board",
        label="Patch board",
        slug_pattern="[a-z][a-z0-9-]*",
        factory=lambda runtime: runtime,
    )
    register_adapter(entry)
    try:
        current = UserSettings.model_validate(
            {"source_boards": {"lever": ["keep"], "zz_patch_board": ["also-keep"]}}
        )
        patch = SettingsPatch.model_validate({"source_boards": {"greenhouse": ["new"]}})
        assert patch.model_dump(exclude_unset=True) == {
            "source_boards": {"greenhouse": ["new"]}
        }
        updated = apply_patch(current, patch)
        assert updated.source_boards.lever == ["keep"]
        assert updated.source_boards.model_dump()["zz_patch_board"] == ["also-keep"]
        assert updated.source_boards.greenhouse == ["new"]
        cleared = apply_patch(
            updated, SettingsPatch.model_validate({"source_boards": {"zz_patch_board": []}})
        )
        assert cleared.source_boards.model_dump()["zz_patch_board"] == []
        assert cleared.source_boards.lever == ["keep"]
    finally:
        unregister_adapter(entry.name)


async def test_settings_are_private_validated_and_persistent(
    settings_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    first = await _create_user()
    second = await _create_user()
    store = SettingsStore(data_dir)

    defaults = await store.get(first)
    assert defaults.sources.model_dump() == ALL_SOURCES_OFF
    assert defaults.dedup_threshold == pytest.approx(0.97)
    assert defaults.followed_companies == []
    assert defaults.followed_keywords == []
    assert defaults.blocked_companies == []
    assert defaults.auto_pipeline is False
    assert defaults.onboarding.initialized is False
    assert defaults.onboarding.completed_steps == []
    assert defaults.onboarding.skipped_steps == []
    assert defaults.onboarding.llm_provider is None
    assert defaults.onboarding.llm_model is None

    patch = SettingsPatch.model_validate(
        {
            "sources": {"greenhouse": True, "remoteok": True},
            "dedup_threshold": 0.983,
            "followed_companies": ["Acme", "Globex"],
            "followed_keywords": ["python", "remote"],
            "auto_pipeline": True,
            "onboarding": {
                "initialized": True,
                "completed_steps": ["profile"],
                "skipped_steps": ["ai"],
                "llm_provider": "ollama",
                "llm_model": "llama3.2",
            },
        }
    )
    updated = await store.update(first, patch)
    assert updated.sources.greenhouse is True
    assert updated.sources.remoteok is True
    assert updated.sources.lever is False
    assert updated.dedup_threshold == pytest.approx(0.983)
    assert updated.followed_companies == ["Acme", "Globex"]
    assert updated.auto_pipeline is True
    assert updated.onboarding.completed_steps == ["profile"]
    assert updated.onboarding.skipped_steps == ["ai"]
    assert updated.onboarding.llm_provider == "ollama"

    assert await store.get(first) == updated
    assert await store.get(second) == UserSettings()
    assert (await store.get(second)).sources.model_dump() == ALL_SOURCES_OFF

    recreated = SettingsStore(data_dir)
    assert await recreated.get(first) == updated

    mirror = _mirror_path(data_dir, first)
    payload = json.loads(mirror.read_text(encoding="utf-8"))
    assert payload["sources"]["greenhouse"] is True
    assert payload["dedup_threshold"] == pytest.approx(0.983)
    assert payload["onboarding"]["llm_model"] == "llama3.2"
    assert mirror.stat().st_mode & 0o777 == 0o600
    assert mirror.parent.stat().st_mode & 0o777 == 0o700

    serialized = updated.model_dump_json()
    assert str(data_dir) not in serialized
    assert str(tmp_path) not in serialized
    lowered = serialized.lower()
    for forbidden in ("secret", "api_key", "database_url", "password", "token"):
        assert forbidden not in lowered

    cleared = await store.update(
        first,
        SettingsPatch.model_validate(
            {
                "sources": {"greenhouse": False},
                "followed_companies": None,
                "onboarding": {"llm_provider": None},
            }
        ),
    )
    assert cleared.sources.greenhouse is False
    assert cleared.sources.remoteok is True
    assert cleared.followed_companies == []
    assert cleared.onboarding.llm_provider is None
    assert cleared.onboarding.llm_model is None


async def test_mutate_applies_a_delta_inside_the_settings_lock(
    settings_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    user_id = await _create_user()
    store = SettingsStore(data_dir)
    await store.update(
        user_id,
        SettingsPatch(blocked_companies=["seed"], followed_companies=["Keep"]),
    )

    def add_second(settings: UserSettings) -> UserSettings:
        document = settings.model_dump(mode="python")
        document["blocked_companies"] = [*document["blocked_companies"], "second"]
        document["auto_pipeline"] = True
        return UserSettings.model_validate(document)

    updated = await store.mutate(user_id, add_second)
    assert updated.blocked_companies == ["seed", "second"]
    assert updated.followed_companies == ["Keep"]
    assert updated.auto_pipeline is True
    assert await store.get(user_id) == updated
    mirror = json.loads(_mirror_path(data_dir, user_id).read_text(encoding="utf-8"))
    assert mirror == updated.model_dump(mode="json")


@pytest.mark.parametrize(
    "payload",
    [
        {"unknown": True},
        {"sources": {"monster": True}},
        {"sources": {"greenhouse": "yes"}},
        {"sources": {"greenhouse": 1}},
        {"dedup_threshold": 0.9699},
        {"dedup_threshold": 1.01},
        {"dedup_threshold": float("nan")},
        {"dedup_threshold": "0.98"},
        {"followed_companies": [""]},
        {"followed_companies": ["   "]},
        {"followed_companies": ["x" * 201]},
        {"followed_companies": ["ok", "bad\x00company"]},
        {"followed_keywords": [""]},
        {"auto_pipeline": "true"},
        {"onboarding": {"llm_provider": "definitely-not-a-provider"}},
        {"onboarding": {"completed_steps": ["bogus"]}},
        {"onboarding": {"skipped_steps": ["profile", "profile"]}},
        {"onboarding": {"llm_model": "bad model!!"}},
        {"onboarding": {"unknown": 1}},
    ],
)
def test_settings_patch_rejects_invalid_values(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SettingsPatch.model_validate(payload)


def test_settings_patch_accepts_the_threshold_floor() -> None:
    patch = SettingsPatch.model_validate({"dedup_threshold": 0.97})
    assert patch.dedup_threshold == pytest.approx(0.97)


async def test_user_settings_rows_are_rls_private(settings_database: str, tmp_path: Path) -> None:
    url = settings_database
    first = await _create_user()
    second = await _create_user()
    store = SettingsStore(tmp_path / "users")
    await store.update(first, SettingsPatch.model_validate({"sources": {"lever": True}}))
    await store.update(second, SettingsPatch.model_validate({"dedup_threshold": 0.99}))

    async with _app_role_session(url, first) as session:
        rows = (await session.scalars(select(UserSettingsRow))).all()
        assert [row.user_id for row in rows] == [first]
        changed = await session.execute(
            update(UserSettingsRow)
            .where(UserSettingsRow.user_id == first)
            .values(document={**rows[0].document, "auto_pipeline": True})
        )
        assert changed.rowcount == 1

    async with _app_role_session(url, second) as session:
        rows = (await session.scalars(select(UserSettingsRow))).all()
        assert [row.user_id for row in rows] == [second]
        invisible = await session.execute(
            update(UserSettingsRow)
            .where(UserSettingsRow.user_id == first)
            .values(document={"auto_pipeline": True})
        )
        assert invisible.rowcount == 0

    with pytest.raises(DBAPIError) as cross_user_insert:
        async with _app_role_session(url, second) as session:
            session.add(UserSettingsRow(user_id=first, document={}))
    assert _sqlstate(cross_user_insert.value) == "42501"

    with pytest.raises(DBAPIError) as anonymous_insert:
        async with _app_role_session(url) as session:
            session.add(UserSettingsRow(user_id=second, document={}))
    assert _sqlstate(anonymous_insert.value) == "42501"

    assert (await store.get(first)).auto_pipeline is True
    assert (await store.get(second)).auto_pipeline is False
    assert (await store.get(second)).dedup_threshold == pytest.approx(0.99)

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            rls = (
                await connection.execute(
                    text(
                        "SELECT c.relrowsecurity, c.relforcerowsecurity "
                        "FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relname = 'user_settings'"
                    )
                )
            ).one()
            policies = set(
                (
                    await connection.execute(
                        text(
                            "SELECT policyname, cmd FROM pg_policies "
                            "WHERE schemaname = 'public' AND tablename = 'user_settings'"
                        )
                    )
                ).all()
            )
            privileges = (
                await connection.execute(
                    text(
                        "SELECT has_table_privilege(:role, 'user_settings', 'SELECT'), "
                        "has_table_privilege(:role, 'user_settings', 'INSERT'), "
                        "has_table_privilege(:role, 'user_settings', 'UPDATE'), "
                        "has_table_privilege(:role, 'user_settings', 'DELETE')"
                    ),
                    {"role": APP_ROLE},
                )
            ).one()
    finally:
        await engine.dispose()
    assert rls == (True, True)
    assert policies == {
        ("user_settings_self", "ALL"),
        ("user_settings_admin_delete", "DELETE"),
        ("user_settings_erasure_owner", "ALL"),
    }
    assert privileges == (True, True, True, True)


async def test_mirror_write_failure_rolls_back_database(
    settings_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = await _create_user()
    store = SettingsStore(tmp_path / "users")

    def fail(*_: object, **__: object) -> None:
        raise OSError("simulated disk failure")

    monkeypatch.setattr(settings_store_module, "_atomic_write_json", fail)
    with pytest.raises(OSError, match="simulated disk failure"):
        await store.update(user_id, SettingsPatch.model_validate({"sources": {"ashby": True}}))

    assert await store.get(user_id) == UserSettings()
    async with session_scope() as session:
        rows = await session.scalar(select(func.count()).select_from(UserSettingsRow))
    assert rows == 0


async def test_database_commit_failure_restores_committed_state(
    settings_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = settings_database
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = SettingsStore(data_dir)
    first = await store.update(user_id, SettingsPatch.model_validate({"dedup_threshold": 0.98}))
    mirror = _mirror_path(data_dir, user_id)
    before = mirror.read_bytes()
    real_scope = settings_store_module.session_scope
    first_call = True

    @asynccontextmanager
    async def failing_scope(*, user_id: UUID) -> AsyncIterator[AsyncSession]:
        nonlocal first_call
        if not first_call:
            async with real_scope(user_id=user_id) as session:
                yield session
            return
        first_call = False
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                await session.begin()
                await set_current_user(session, user_id)
                yield session
                await session.rollback()
                raise RuntimeError("simulated database commit failure")
        finally:
            await engine.dispose()

    monkeypatch.setattr(settings_store_module, "session_scope", failing_scope)
    with pytest.raises(RuntimeError, match="simulated database commit failure"):
        await store.update(user_id, SettingsPatch.model_validate({"dedup_threshold": 0.995}))

    monkeypatch.setattr(settings_store_module, "session_scope", real_scope)
    assert await store.get(user_id) == first
    assert mirror.read_bytes() == before
    assert json.loads(before.decode("utf-8"))["dedup_threshold"] == pytest.approx(0.98)


async def test_mirror_refuses_symlinks_and_invalid_user_ids(
    settings_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    data_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    user_id = await _create_user()
    (data_dir / str(user_id)).symlink_to(outside, target_is_directory=True)

    store = SettingsStore(data_dir)
    with pytest.raises(UnsafeSettingsPath):
        await store.update(user_id, SettingsPatch.model_validate({"sources": {"lever": True}}))
    assert list(outside.iterdir()) == []
    assert await store.get(user_id) == UserSettings()

    with pytest.raises(UnsafeSettingsPath):
        await store.get("../../etc/passwd")  # type: ignore[arg-type]

    second = await _create_user()
    second_directory = data_dir / str(second)
    second_directory.mkdir()
    (second_directory / "settings.json").symlink_to(outside / "stolen.json")
    with pytest.raises(UnsafeSettingsPath):
        await store.update(second, SettingsPatch.model_validate({"sources": {"lever": True}}))
    assert not (outside / "stolen.json").exists()
    assert await store.get(second) == UserSettings()

    symlinked_root = tmp_path / "linked-users"
    symlinked_root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(UnsafeSettingsPath):
        SettingsStore(symlinked_root)

    dangling_root = tmp_path / "dangling-users"
    dangling_root.symlink_to(tmp_path / "missing-target", target_is_directory=True)
    with pytest.raises(UnsafeSettingsPath):
        SettingsStore(dangling_root)


async def test_user_settings_migration_is_reversible(settings_database: str) -> None:
    url = settings_database

    async def schema_state() -> tuple[str | None, set[str]]:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
                tables = set(
                    (
                        await connection.execute(
                            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                        )
                    ).scalars()
                )
        finally:
            await engine.dispose()
        return revision, tables

    revision, tables = await schema_state()
    assert revision == "0025_sources_closures"
    assert "user_settings" in tables

    await asyncio.to_thread(_downgrade_to, url, "0001_identity")
    revision, tables = await schema_state()
    assert revision == "0001_identity"
    assert "user_settings" not in tables
    assert "users" in tables

    await upgrade_head(url)
    revision, tables = await schema_state()
    assert revision == "0025_sources_closures"
    assert "user_settings" in tables


def _downgrade_to(url: str, revision: str) -> None:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.downgrade(config, revision)


async def test_api_settings_validation_and_setup_after_restart(
    fresh_boot_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    settings = Settings(database_url=fresh_boot_database)

    async def exercise_first(app: object) -> tuple[dict[str, object], dict[str, object]]:
        transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
        async with app.router.lifespan_context(app):  # type: ignore[attr-defined]
            client = httpx.AsyncClient(transport=transport, base_url="http://localhost")
            async with client:
                first = await client.get("/api/settings")
                assert first.status_code == 200
                assert first.headers["cache-control"] == "no-store"
                assert set(first.json()) == SETTINGS_FIELDS
                assert first.json()["sources"] == ALL_SOURCES_OFF
                assert first.json()["dedup_threshold"] == pytest.approx(0.97)
                assert str(data_dir) not in first.text

                sources = await client.get("/api/sources")
                assert sources.status_code == 200
                assert sources.headers["cache-control"] == "no-store"
                assert [row["id"] for row in sources.json()] == list(adapter_names())
                source_states = {row["id"]: row for row in sources.json()}
                for name in ("greenhouse", "lever", "remoteok", "jobicy"):
                    assert source_states[name]["available"] is True
                for name in ("ashby", "smartrecruiters", "airtable"):
                    assert source_states[name]["available"] is False
                    assert "robots.txt" in source_states[name]["reason"]
                assert source_states["linkedin"]["available"] is False
                assert "approved LinkedIn read API" in source_states["linkedin"]["reason"]
                assert all(row["enabled"] is False for row in sources.json())

                for invalid in (
                    {"sources": {"monster": True}},
                    {"dedup_threshold": 0.5},
                    {"unexpected": True},
                ):
                    rejected = await client.put("/api/settings", json=invalid)
                    assert rejected.status_code == 422, invalid
                    assert rejected.headers["cache-control"] == "no-store", invalid
                    assert isinstance(rejected.json()["detail"], list), invalid
                    assert str(data_dir) not in rejected.text

                accepted = await client.put(
                    "/api/settings",
                    json={
                        "sources": {"greenhouse": True},
                        "dedup_threshold": 0.981,
                        "followed_companies": ["Acme"],
                        "onboarding": {
                            "initialized": True,
                            "completed_steps": ["profile"],
                            "llm_provider": "ollama",
                            "llm_model": "llama3.2",
                        },
                    },
                )
                assert accepted.status_code == 200
                body = accepted.json()
                assert body["sources"]["greenhouse"] is True
                assert str(data_dir) not in accepted.text

                conflicting = await client.put(
                    "/api/settings", json={"onboarding": {"skipped_steps": ["profile"]}}
                )
                assert conflicting.status_code == 422
                assert conflicting.headers["cache-control"] == "no-store"
                assert conflicting.json()["detail"][0]["msg"].startswith(
                    "Value error, a step cannot be both"
                )
                assert str(data_dir) not in conflicting.text

                setup = await client.get("/api/setup/status")
                assert setup.status_code == 200
                status = setup.json()
                assert status["first_run"] is False
                assert status["sources"][0] == {
                    "id": "greenhouse",
                    "label": "Greenhouse",
                    "available": True,
                    "enabled": True,
                }
                assert status["llm"]["provider"] == "ollama"
                assert status["steps"][0]["status"] == "complete"
                return body, status

    first_body, first_status = await exercise_first(
        create_app(settings, require_web=False, data_dir=data_dir)
    )

    restarted = create_app(settings, require_web=False, data_dir=data_dir)
    transport = httpx.ASGITransport(app=restarted)
    async with restarted.router.lifespan_context(restarted):
        client = httpx.AsyncClient(transport=transport, base_url="http://localhost")
        async with client:
            persisted = await client.get("/api/settings")
            assert persisted.status_code == 200
            assert persisted.json() == first_body
            assert str(data_dir) not in persisted.text
            persisted_sources = await client.get("/api/sources")
            assert persisted_sources.status_code == 200
            assert persisted_sources.json()[0]["enabled"] is True
            assert persisted_sources.json()[0]["resting_until"] is None
            until = datetime.now(UTC) + timedelta(hours=1)
            await PostgresSourceSync().rest("greenhouse", until)
            resting = (await client.get("/api/sources")).json()
            assert datetime.fromisoformat(resting[0]["resting_until"]) == until
            persisted_setup = await client.get("/api/setup/status")
            assert persisted_setup.status_code == 200
            assert persisted_setup.json() == first_status

            replayed = await client.put("/api/settings", json=first_body)
            assert replayed.status_code == 200
            assert replayed.json() == first_body
            assert (await client.get("/api/settings")).json() == first_body


async def test_api_settings_requires_identity_in_authenticated_mode(
    fresh_boot_database: str, tmp_path: Path
) -> None:
    app = create_app(
        Settings(
            database_url=fresh_boot_database,
            local_single_user=False,
            allow_remote=True,
            allowed_hosts=("hireex.ai",),
            jwt_secret="settings-identity-secret-" + "s" * 32,
            data_dir=tmp_path / "users",
        ),
        require_web=False,
        data_dir=tmp_path / "users",
    )
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        client = httpx.AsyncClient(transport=transport, base_url="http://hireex.ai")
        async with client:
            assert (await client.get("/api/settings")).status_code == 401
            assert (await client.get("/api/sources")).status_code == 401
            assert (
                await client.put("/api/settings", json={"sources": {"lever": True}})
            ).status_code == 401


async def test_restore_failure_logs_without_exposing_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = SettingsStore(tmp_path / "users")
    user_id = uuid4()

    class FailingScope:
        async def __aenter__(self) -> object:
            raise OSError(f"denied {tmp_path} secret-value")

        async def __aexit__(self, *_: object) -> bool:
            return False

    monkeypatch.setattr(settings_store_module, "session_scope", lambda *, user_id: FailingScope())
    with caplog.at_level(logging.WARNING, logger="hireex.settings"):
        await store._restore_from_database(user_id)
    assert "settings mirror restore failed" in caplog.text
    assert str(tmp_path) not in caplog.text
    assert "secret-value" not in caplog.text


def test_settings_data_dir_is_explicit_and_conflict_is_rejected(tmp_path: Path) -> None:
    secret = "settings-data-dir-secret-" + "s" * 32
    with pytest.raises(ValueError, match="explicit data_dir"):
        Settings(
            local_single_user=False,
            allow_remote=True,
            allowed_hosts=("hireex.ai",),
            jwt_secret=secret,
        )

    configured = Settings(
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("hireex.ai",),
        jwt_secret=secret,
        data_dir=tmp_path / "configured",
    )
    assert configured.data_dir == tmp_path / "configured"
    assert str(tmp_path) not in repr(configured)

    loaded = load_settings(
        {
            "HIREEX_LOCAL_SINGLE_USER": "false",
            "HIREEX_ALLOW_REMOTE": "true",
            "HIREEX_ALLOWED_HOSTS": "hireex.ai",
            "HIREEX_JWT_SECRET": secret,
            "HIREEX_DATA_DIR": str(tmp_path / "loaded"),
        }
    )
    assert loaded.data_dir == tmp_path / "loaded"

    with pytest.raises(ValueError, match="blank"):
        load_settings({"HIREEX_DATA_DIR": "   "})

    app = create_app(configured, require_web=False)
    assert app.state.settings_store.data_dir == tmp_path / "configured"
    with pytest.raises(ValueError, match="conflicts with Settings.data_dir"):
        create_app(configured, require_web=False, data_dir=tmp_path / "other")
    same = create_app(configured, require_web=False, data_dir=tmp_path / "configured")
    assert same.state.settings_store.data_dir == tmp_path / "configured"


async def test_default_data_directory_is_this_repositorys_ignored_data(
    fresh_boot_database: str,
) -> None:
    app = create_app(Settings(database_url=fresh_boot_database), require_web=False)
    assert app.state.settings_store.data_dir == PROJECT_ROOT / "data" / "users"
    assert "data/" in (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")


async def test_store_get_for_unknown_user_returns_defaults(
    settings_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "users")
    assert await store.get(uuid4()) == UserSettings()


async def test_setup_status_requires_identity_before_defaults(
    fresh_boot_database: str, tmp_path: Path
) -> None:
    settings = Settings(
        database_url=fresh_boot_database,
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("hireex.ai",),
        jwt_secret="settings-setup-secret-" + "s" * 32,
        data_dir=tmp_path / "users",
    )
    app = create_app(settings, require_web=False, data_dir=tmp_path / "users")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://hireex.ai") as client:
        pre_ready = await client.get("/api/setup/status")
        assert pre_ready.status_code == 401
        assert "first_run" not in pre_ready.text
        assert pre_ready.headers["www-authenticate"] == "Bearer"

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://hireex.ai") as client,
    ):
        after_ready = await client.get("/api/setup/status")
        assert after_ready.status_code == 401
        assert "first_run" not in after_ready.text

    lite = create_app(
        Settings(database_url=fresh_boot_database),
        require_web=False,
        data_dir=tmp_path / "lite-users",
    )
    lite_transport = httpx.ASGITransport(app=lite)
    async with httpx.AsyncClient(transport=lite_transport, base_url="http://localhost") as client:
        local = await client.get("/api/setup/status")
    assert local.status_code == 200
    assert local.json()["first_run"] is True
    assert local.json()["ready"] is False
    assert all(source["enabled"] is False for source in local.json()["sources"])


def test_setup_reports_effective_sources_for_an_older_installation() -> None:
    from app.routes.setup import setup_status_from_settings
    from app.settings_store import UserSettings

    settings = UserSettings.model_validate(
        {"sources": {"ashby": True, "smartrecruiters": True, "lever": True}}
    )
    status = setup_status_from_settings(settings, ready=True)
    sources = {s.id: s for s in status.sources}
    for name in ("ashby", "smartrecruiters"):
        assert not sources[name].available
        assert not sources[name].enabled
    assert sources["lever"].available and sources["lever"].enabled
    assert settings.sources.ashby and settings.sources.smartrecruiters


async def _wait_for_advisory_lock_wait(url: str, *, timeout: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        while asyncio.get_running_loop().time() < deadline:
            async with engine.connect() as connection:
                waiting = await connection.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE wait_event_type = 'Lock' "
                        "AND query LIKE '%pg_advisory_xact_lock%'"
                    )
                )
            if waiting:
                return
            await asyncio.sleep(0.05)
    finally:
        await engine.dispose()
    raise AssertionError("second update never waited for the per-user advisory lock")


async def test_concurrent_updates_hold_a_per_user_lock_and_merge(
    settings_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = settings_database
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = SettingsStore(data_dir)
    real_write = settings_store_module._atomic_write_json
    at_mirror = threading.Event()
    release = threading.Event()
    calls = {"count": 0}

    def held_write(data_dir_arg: Path, user: object, payload: dict[str, object]) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            at_mirror.set()
            assert release.wait(timeout=30), "first mirror write was never released"
        real_write(data_dir_arg, user, payload)

    monkeypatch.setattr(settings_store_module, "session_scope", _thread_aware_session_scope)
    monkeypatch.setattr(settings_store_module, "_atomic_write_json", held_write)

    results: list[UserSettings] = []
    errors: list[BaseException] = []
    first_thread = _update_in_thread(
        store,
        user_id,
        SettingsPatch.model_validate({"sources": {"greenhouse": True}, "dedup_threshold": 0.98}),
        url,
        results,
        errors,
    )
    assert await asyncio.to_thread(at_mirror.wait, 10.0)
    second = asyncio.create_task(
        store.update(
            user_id,
            SettingsPatch.model_validate({"sources": {"lever": True}, "auto_pipeline": True}),
        )
    )
    lock_waited = True
    try:
        await _wait_for_advisory_lock_wait(url)
    except AssertionError:
        lock_waited = False
    finally:
        release.set()
    await asyncio.wait_for(asyncio.to_thread(first_thread.join, 30), timeout=35)
    first_result = await asyncio.wait_for(second, timeout=30)
    assert lock_waited, "second update never waited for the per-user advisory lock"
    assert not errors
    assert len(results) == 1
    assert results[0].sources.greenhouse is True
    assert results[0].dedup_threshold == pytest.approx(0.98)
    assert first_result.sources.lever is True

    final = await store.get(user_id)
    assert final.sources.greenhouse is True
    assert final.sources.lever is True
    assert final.dedup_threshold == pytest.approx(0.98)
    assert final.auto_pipeline is True

    async with session_scope() as session:
        row = await session.get(UserSettingsRow, user_id)
    assert row is not None
    assert UserSettings.model_validate(row.document) == final
    assert json.loads(
        _mirror_path(data_dir, user_id).read_text(encoding="utf-8")
    ) == final.model_dump(mode="json")


async def test_three_party_restore_keeps_last_committed_mirror(
    settings_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = settings_database
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = SettingsStore(data_dir)
    winner = await store.update(
        user_id, SettingsPatch.model_validate({"sources": {"remoteok": True}})
    )
    mirror = _mirror_path(data_dir, user_id)
    assert json.loads(mirror.read_text(encoding="utf-8")) == winner.model_dump(mode="json")

    real_write = settings_store_module._atomic_write_json

    def failing_waiter_write(data_dir_arg: Path, user: object, payload: dict[str, object]) -> None:
        sources = payload["sources"]
        assert isinstance(sources, dict)
        if sources["lever"]:
            raise OSError("simulated waiter mirror failure")
        real_write(data_dir_arg, user, payload)

    real_restore = SettingsStore._restore_from_database
    at_restore = threading.Event()
    release_restore = threading.Event()

    async def held_restore(self: SettingsStore, restore_user: UUID) -> None:
        at_restore.set()
        released = await asyncio.to_thread(release_restore.wait, 30)
        assert released, "waiter restore was never released"
        await real_restore(self, restore_user)

    monkeypatch.setattr(settings_store_module, "session_scope", _thread_aware_session_scope)
    monkeypatch.setattr(settings_store_module, "_atomic_write_json", failing_waiter_write)
    monkeypatch.setattr(SettingsStore, "_restore_from_database", held_restore)

    results: list[UserSettings] = []
    errors: list[BaseException] = []
    waiter_thread = _update_in_thread(
        store,
        user_id,
        SettingsPatch.model_validate({"sources": {"lever": True}}),
        url,
        results,
        errors,
    )
    assert await asyncio.to_thread(at_restore.wait, 10.0)

    third = asyncio.create_task(
        store.update(
            user_id,
            SettingsPatch.model_validate({"sources": {"ashby": True}, "dedup_threshold": 0.99}),
        )
    )
    await asyncio.sleep(1.0)
    release_restore.set()
    await asyncio.wait_for(asyncio.to_thread(waiter_thread.join, 30), timeout=35)
    await asyncio.wait_for(third, timeout=30)

    assert len(errors) == 1
    assert isinstance(errors[0], OSError)

    final = await store.get(user_id)
    assert final.sources.remoteok is True
    assert final.sources.ashby is True
    assert final.sources.lever is False
    assert final.dedup_threshold == pytest.approx(0.99)
    assert json.loads(mirror.read_text(encoding="utf-8")) == final.model_dump(mode="json")


async def test_commit_failure_after_newer_commit_restores_last_committed_mirror(
    settings_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = settings_database
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = SettingsStore(data_dir)
    seed = await store.update(
        user_id, SettingsPatch.model_validate({"sources": {"remoteok": True}})
    )
    mirror = _mirror_path(data_dir, user_id)
    assert json.loads(mirror.read_text(encoding="utf-8")) == seed.model_dump(mode="json")

    real_scope = settings_store_module.session_scope
    at_rollback = asyncio.Event()
    release_failure = asyncio.Event()
    first_call = True

    @asynccontextmanager
    async def failing_commit_scope(*, user_id: UUID) -> AsyncIterator[AsyncSession]:
        nonlocal first_call
        if not first_call:
            async with real_scope(user_id=user_id) as session:
                yield session
            return
        first_call = False
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                await session.begin()
                await set_current_user(session, user_id)
                yield session
                await session.rollback()
                at_rollback.set()
                await release_failure.wait()
                raise RuntimeError("simulated commit failure")
        finally:
            await engine.dispose()

    monkeypatch.setattr(settings_store_module, "session_scope", failing_commit_scope)

    failed = asyncio.create_task(
        store.update(user_id, SettingsPatch.model_validate({"sources": {"greenhouse": True}}))
    )
    await asyncio.wait_for(at_rollback.wait(), timeout=10)
    newest = await store.update(user_id, SettingsPatch.model_validate({"sources": {"ashby": True}}))
    release_failure.set()
    with pytest.raises(RuntimeError, match="simulated commit failure"):
        await asyncio.wait_for(failed, timeout=10)

    committed = await store.get(user_id)
    assert committed == newest
    assert committed.sources.remoteok is True
    assert committed.sources.ashby is True
    assert committed.sources.greenhouse is False
    assert json.loads(mirror.read_text(encoding="utf-8")) == committed.model_dump(mode="json")


def _restore_in_thread(
    store: SettingsStore, user_id: UUID, url: str, errors: list[BaseException]
) -> threading.Thread:
    def target() -> None:
        database = Database(url)
        _thread_local.database = database

        async def run() -> None:
            try:
                await store._restore_from_database(user_id)
            except BaseException as error:
                errors.append(error)
            finally:
                await database.close()

        try:
            asyncio.run(run())
        finally:
            _thread_local.database = None

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


async def test_writer_blocks_while_restore_holds_lock_and_final_mirror_matches(
    settings_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = settings_database
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = SettingsStore(data_dir)
    seed = await store.update(
        user_id, SettingsPatch.model_validate({"sources": {"remoteok": True}})
    )
    mirror = _mirror_path(data_dir, user_id)
    assert json.loads(mirror.read_text(encoding="utf-8")) == seed.model_dump(mode="json")

    real_write = settings_store_module._atomic_write_json
    at_restore_mirror = threading.Event()
    release_restore = threading.Event()
    calls = {"count": 0}

    def held_first_write(data_dir_arg: Path, user: object, payload: dict[str, object]) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            at_restore_mirror.set()
            assert release_restore.wait(timeout=30), "restore mirror write was never released"
        real_write(data_dir_arg, user, payload)

    monkeypatch.setattr(settings_store_module, "session_scope", _thread_aware_session_scope)
    monkeypatch.setattr(settings_store_module, "_atomic_write_json", held_first_write)

    restore_errors: list[BaseException] = []
    restore_thread = _restore_in_thread(store, user_id, url, restore_errors)
    assert await asyncio.to_thread(at_restore_mirror.wait, 10.0)

    writer = asyncio.create_task(
        store.update(user_id, SettingsPatch.model_validate({"sources": {"ashby": True}}))
    )
    lock_waited = True
    try:
        await _wait_for_advisory_lock_wait(url, timeout=2.0)
    except AssertionError:
        lock_waited = False
    assert not writer.done()
    release_restore.set()
    await asyncio.wait_for(asyncio.to_thread(restore_thread.join, 30), timeout=35)
    updated = await asyncio.wait_for(writer, timeout=30)

    assert lock_waited, "writer did not block while restore held the per-user lock"
    assert not restore_errors
    committed = await store.get(user_id)
    assert committed == updated
    assert committed.sources.remoteok is True
    assert committed.sources.ashby is True
    assert json.loads(mirror.read_text(encoding="utf-8")) == committed.model_dump(mode="json")


def test_workspace_preferences_are_bounded_queries_and_stoplists() -> None:
    with pytest.raises(ValidationError):
        SettingsPatch(followed_companies=["A", "B", "C", "D"])
    with pytest.raises(ValidationError):
        SettingsPatch(followed_keywords=["a", "b", "c", "d", "e", "f"])
    with pytest.raises(ValidationError):
        WorkspacePreferences(dedup_threshold=0.96)

    legacy = UserSettings.model_validate(
        {
            "followed_companies": ["A", "B", "C", "D"],
            "followed_keywords": ["a", "b", "c", "d", "e", "f"],
            "blocked_companies": ["Acme"],
        }
    )
    assert len(legacy.followed_companies) == 4
    assert len(legacy.followed_keywords) == 6
    legacy_preferences = WorkspacePreferences.from_settings(legacy)
    assert legacy_preferences.query.companies == ("A", "B", "C")
    assert legacy_preferences.query.keywords == ("a", "b", "c", "d", "e")
    assert legacy_preferences.blocks("acme") is True

    long_workspace = WorkspacePreferences(
        followed_companies=["A", "B", "C", "D"],
        followed_keywords=["a", "b", "c", "d", "e", "f"],
    )
    assert long_workspace.query.companies == ("A", "B", "C")
    assert long_workspace.query.keywords == ("a", "b", "c", "d", "e")

    preferences = WorkspacePreferences(
        followed_companies=["Acme", "Globex", "Initech"],
        followed_keywords=["python", "postgresql", "fastapi", "remote", "backend"],
        blocked_companies=["Acme"],
        dedup_threshold=0.98,
    )
    assert len(preferences.query.companies) == 3
    assert len(preferences.query.keywords) == 5
    assert preferences.query.companies[0] == "Acme"
    assert preferences.blocks("  acme  ") is True
    assert preferences.blocks("Globex") is False
    assert set(preferences.model_dump()) == {
        "followed_companies",
        "followed_keywords",
        "blocked_companies",
        "dedup_threshold",
    }
    assert not hasattr(preferences, "subscription")
    assert not hasattr(preferences, "feed")

    patch = SettingsPatch(
        followed_companies=["Acme", "Globex", "Initech"],
        followed_keywords=["python", "postgresql", "fastapi", "remote", "backend"],
        blocked_companies=["Acme", "Initech"],
    )
    merged = apply_patch(UserSettings(), patch)
    assert merged.blocked_companies == ["Acme", "Initech"]
    assert WorkspacePreferences.from_settings(merged).query.companies == (
        "Acme",
        "Globex",
        "Initech",
    )


async def test_legacy_long_settings_still_load_and_query_first_three_five(
    settings_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    legacy_document = {
        "followed_companies": ["Acme", "Globex", "Initech", "Umbrella"],
        "followed_keywords": ["python", "postgresql", "fastapi", "remote", "backend", "sql"],
        "blocked_companies": ["Umbrella"],
    }
    async with session_scope(user_id=user_id) as session:
        session.add(UserSettingsRow(user_id=user_id, document=legacy_document))
    store = SettingsStore(tmp_path / "users")

    stored = await store.get(user_id)
    assert stored.followed_companies == ["Acme", "Globex", "Initech", "Umbrella"]
    assert len(stored.followed_keywords) == 6
    preferences = WorkspacePreferences.from_settings(stored)
    assert preferences.query.companies == ("Acme", "Globex", "Initech")
    assert preferences.query.keywords == (
        "python",
        "postgresql",
        "fastapi",
        "remote",
        "backend",
    )
    assert preferences.blocks("Umbrella") is True

    with pytest.raises(ValidationError):
        SettingsPatch(followed_companies=["A", "B", "C", "D"])
    with pytest.raises(ValidationError):
        SettingsPatch(followed_keywords=["a", "b", "c", "d", "e", "f"])


def test_registry_registers_sources_without_editing_the_builtin_tuple() -> None:
    entry = AdapterEntry(
        name="zz_probe_available",
        label="Example Board",
        description="A test-only public board.",
        base_url="https://apply.zz_probe_available.com",
        slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
        factory=lambda runtime: runtime,
    )
    register_adapter(entry)
    try:
        assert "zz_probe_available" in adapter_names()
        assert get_adapter("zz_probe_available") == entry
        assert get_adapter("zz_probe_available").available is True

        patch = SettingsPatch.model_validate({"sources": {"zz_probe_available": True}})
        merged = apply_patch(UserSettings(), patch)
        assert merged.sources.model_dump()["zz_probe_available"] is True
        assert merged.sources.greenhouse is False

        with pytest.raises(ValidationError):
            SettingsPatch.model_validate({"sources": {"not_registered": True}})
        with pytest.raises(ValueError, match="already registered"):
            register_adapter(entry)
    finally:
        unregister_adapter("zz_probe_available")
    assert get_adapter("zz_probe_available") is None
    with pytest.raises(ValidationError):
        SettingsPatch.model_validate({"sources": {"zz_probe_available": True}})


def test_registry_lists_unavailable_adapters_with_a_reason() -> None:
    entry = AdapterEntry(
        name="zz_probe_unavailable",
        label="Indeed",
        description="Indeed partner feed.",
        unavailable_reason="no API credentials configured",
    )
    register_adapter(entry)
    try:
        listed = get_adapter("zz_probe_unavailable")
        assert listed is not None
        assert listed.available is False
        assert "zz_probe_unavailable" in adapter_names()
        assert UserSettings().sources.model_dump()["zz_probe_unavailable"] is False
    finally:
        unregister_adapter("zz_probe_unavailable")


async def test_sources_api_reports_every_registry_entry(
    fresh_boot_database: str, tmp_path: Path
) -> None:
    register_adapter(
        AdapterEntry(
            name="zz_probe_available",
            label="Example Board",
            description="A test-only public board.",
            base_url="https://apply.zz_probe_available.com",
            slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
            factory=lambda runtime: runtime,
        )
    )
    register_adapter(
        AdapterEntry(
            name="zz_probe_unavailable",
            label="Indeed",
            description="Indeed partner feed.",
            unavailable_reason="no API credentials configured",
        )
    )
    try:
        app = create_app(
            Settings(database_url=fresh_boot_database),
            require_web=False,
            data_dir=tmp_path / "users",
        )
        transport = httpx.ASGITransport(app=app)
        async with app.router.lifespan_context(app):
            client = httpx.AsyncClient(transport=transport, base_url="http://localhost")
            async with client:
                sources = await client.get("/api/sources")
                assert sources.status_code == 200
                rows = sources.json()
                assert [row["id"] for row in rows] == list(adapter_names())

                zz_probe_available = next(row for row in rows if row["id"] == "zz_probe_available")
                assert zz_probe_available["available"] is True
                assert zz_probe_available["reason"] is None
                assert zz_probe_available["slug_pattern"] == "[A-Za-z0-9][A-Za-z0-9_-]{0,63}"
                assert zz_probe_available["board_kind"] == "slug"
                assert next(row for row in rows if row["id"] == "airtable")["board_kind"] == "feed"
                assert next(row for row in rows if row["id"] == "jobicy")["board_kind"] == "none"

                zz_probe_unavailable = next(
                    row for row in rows if row["id"] == "zz_probe_unavailable"
                )
                assert zz_probe_unavailable["available"] is False
                assert zz_probe_unavailable["reason"] == "no API credentials configured"
                assert zz_probe_unavailable["enabled_by_default"] is False

                accepted = await client.put(
                    "/api/settings", json={"sources": {"zz_probe_available": True}}
                )
                assert accepted.status_code == 200
                assert accepted.json()["sources"]["zz_probe_available"] is True

                rejected = await client.put(
                    "/api/settings", json={"sources": {"not_registered": True}}
                )
                assert rejected.status_code == 422
    finally:
        unregister_adapter("zz_probe_available")
        unregister_adapter("zz_probe_unavailable")


def test_plugin_source_boards_accept_slug_and_feed_boards() -> None:
    from app.settings_store import SourceBoards

    slug_entry = AdapterEntry(
        name="zz_probe_board",
        label="Probe Board",
        description="A test-only slug board.",
        slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
        factory=lambda runtime: runtime,
    )
    feed_entry = AdapterEntry(
        name="zz_probe_feed",
        label="Probe Feed",
        description="A test-only feed board.",
        feed_boards=True,
        factory=lambda runtime: runtime,
    )
    register_adapter(slug_entry)
    register_adapter(feed_entry)
    try:
        assert UserSettings().source_boards.model_dump()["zz_probe_board"] == []
        assert UserSettings().source_boards.model_dump()["zz_probe_feed"] == []

        assert SourceBoards(zz_probe_board=["acme-labs"]).model_dump()[
            "zz_probe_board"
        ] == ["acme-labs"]
        with pytest.raises(ValueError):
            SourceBoards(zz_probe_board=["bad token"])
        with pytest.raises(ValueError):
            SourceBoards(zz_probe_board=["acme", "acme"])
        with pytest.raises(ValueError):
            SourceBoards(zz_probe_board=[f"acme-{index}" for index in range(21)])

        assert SourceBoards(zz_probe_feed=["https://feeds.example.test/jobs"]).model_dump()[
            "zz_probe_feed"
        ] == ["https://feeds.example.test/jobs"]
        with pytest.raises(ValueError):
            SourceBoards(zz_probe_feed=["not a feed url"])
        with pytest.raises(ValueError):
            SourceBoards(
                zz_probe_feed=[
                    "https://feeds.example.test/a",
                    "https://feeds.example.test/a",
                ]
            )

        patch = SettingsPatch.model_validate(
            {
                "sources": {"zz_probe_board": True, "zz_probe_feed": True},
                "source_boards": {
                    "zz_probe_board": ["acme"],
                    "zz_probe_feed": ["https://feeds.example.test/jobs"],
                },
            }
        )
        merged = apply_patch(UserSettings(), patch)
        assert merged.sources.model_dump()["zz_probe_board"] is True
        assert merged.sources.model_dump()["zz_probe_feed"] is True
        assert merged.source_boards.model_dump()["zz_probe_board"] == ["acme"]
        assert merged.source_boards.model_dump()["zz_probe_feed"] == [
            "https://feeds.example.test/jobs"
        ]

        with pytest.raises(ValidationError):
            SettingsPatch.model_validate({"source_boards": {"not_registered": ["x"]}})
        with pytest.raises(ValidationError):
            SettingsPatch.model_validate({"source_boards": {"remoteok": ["x"]}})
    finally:
        unregister_adapter("zz_probe_board")
        unregister_adapter("zz_probe_feed")

    stored = UserSettings.model_validate(
        {
            "source_boards": {"zz_probe_board": ["acme"], "greenhouse": ["g"]},
            "dedup_threshold": 0.98,
        }
    )
    assert stored.source_boards.model_dump()["greenhouse"] == ["g"]
    assert "zz_probe_board" not in stored.source_boards.model_dump()
    with pytest.raises(ValidationError):
        SettingsPatch.model_validate({"source_boards": {"zz_probe_board": ["acme"]}})


def test_score_limit_defaults_and_patch() -> None:
    assert UserSettings().score_limit == 20
    assert SettingsPatch.model_validate({"score_limit": 0}).score_limit == 0
    assert SettingsPatch.model_validate({"score_limit": 5}).score_limit == 5
    merged = apply_patch(
        UserSettings(), SettingsPatch.model_validate({"score_limit": 7})
    )
    assert merged.score_limit == 7
    for bad in (-1, 1001, 1.5, "5", True):
        with pytest.raises(ValidationError):
            SettingsPatch.model_validate({"score_limit": bad})
        with pytest.raises(ValidationError):
            UserSettings.model_validate(
                {**UserSettings().model_dump(), "score_limit": bad}
            )
    # None in a patch means "reset to default"
    assert (
        apply_patch(
            UserSettings(score_limit=9),
            SettingsPatch.model_validate({"score_limit": None}),
        ).score_limit
        == 20
    )


@pytest.mark.parametrize("mode", ["guided", "standard", "power"])
def test_experience_mode_accepts_each_mode(mode: str) -> None:
    assert UserSettings(experience_mode=mode).experience_mode == mode  # type: ignore[arg-type]
    assert SettingsPatch.model_validate({"experience_mode": mode}).experience_mode == mode


@pytest.mark.parametrize(
    "payload",
    [
        {"experience_mode": "expert"},
        {"experience_mode": ""},
        {"experience_mode": "GUIDED"},
        {"experience_mode": "standard "},
        {"experience_mode": 1},
        {"experience_mode": None},
    ],
)
def test_experience_mode_rejects_invalid_values(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SettingsPatch.model_validate(payload)
    with pytest.raises(ValidationError):
        UserSettings.model_validate({**UserSettings().model_dump(), **payload})


def test_experience_mode_defaults_to_standard_and_survives_apply_patch() -> None:
    assert UserSettings().experience_mode == "standard"
    seeded = apply_patch(
        UserSettings(experience_mode="guided"),
        SettingsPatch.model_validate({"dedup_threshold": 0.99}),
    )
    assert seeded.experience_mode == "guided"
    assert seeded.dedup_threshold == pytest.approx(0.99)


async def test_experience_mode_persists_across_store_recreation(
    settings_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = SettingsStore(data_dir)
    updated = await store.update(
        user_id, SettingsPatch.model_validate({"experience_mode": "power"})
    )
    assert updated.experience_mode == "power"

    recreated = SettingsStore(data_dir)
    assert (await recreated.get(user_id)).experience_mode == "power"
    mirror = json.loads(_mirror_path(data_dir, user_id).read_text(encoding="utf-8"))
    assert mirror["experience_mode"] == "power"


async def test_experience_mode_is_isolated_per_user_and_touches_nothing_else(
    settings_database: str, tmp_path: Path
) -> None:
    first = await _create_user()
    second = await _create_user()
    store = SettingsStore(tmp_path / "users")

    seeded = await store.update(
        first,
        SettingsPatch.model_validate(
            {
                "sources": {"greenhouse": True},
                "dedup_threshold": 0.99,
                "followed_companies": ["Acme"],
                "onboarding": {
                    "initialized": True,
                    "completed_steps": ["profile"],
                    "llm_provider": "ollama",
                    "llm_model": "llama3.2",
                },
            }
        ),
    )
    before = seeded.model_dump(mode="json")

    changed = await store.update(
        first, SettingsPatch.model_validate({"experience_mode": "guided"})
    )
    assert changed.experience_mode == "guided"
    after = changed.model_dump(mode="json")
    for field, value in before.items():
        if field != "experience_mode":
            assert after[field] == value, field

    assert (await store.get(second)) == UserSettings()
    assert (await store.get(second)).experience_mode == "standard"


async def test_experience_mode_reaches_api_and_restart(
    fresh_boot_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    settings = Settings(database_url=fresh_boot_database)
    app = create_app(settings, require_web=False, data_dir=data_dir)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
    ):
        assert (await client.get("/api/settings")).json()["experience_mode"] == "standard"
        rejected = await client.put("/api/settings", json={"experience_mode": "expert"})
        assert rejected.status_code == 422
        rejected_null = await client.put("/api/settings", json={"experience_mode": None})
        assert rejected_null.status_code == 422
        accepted = await client.put("/api/settings", json={"experience_mode": "power"})
        assert accepted.status_code == 200
        assert accepted.json()["experience_mode"] == "power"
        settings_after = (await client.get("/api/settings")).json()
        assert settings_after["sources"] == accepted.json()["sources"]
        assert accepted.json()["onboarding"]["llm_provider"] is None
        assert accepted.json()["onboarding"]["llm_model"] is None

    restarted = create_app(settings, require_web=False, data_dir=data_dir)
    restarted_transport = httpx.ASGITransport(app=restarted)
    async with (
        restarted.router.lifespan_context(restarted),
        httpx.AsyncClient(transport=restarted_transport, base_url="http://localhost") as client,
    ):
        assert (await client.get("/api/settings")).json()["experience_mode"] == "power"
