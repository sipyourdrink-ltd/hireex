from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import tomllib
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import app.profile_store as profile_store_module
from app.config import Settings
from app.db import Database, session_scope, upgrade_head
from app.main import create_app
from app.persistence import atomic_write_bytes, remove_file
from app.profile_store import (
    ProfileLimitError,
    ProfileStore,
    ProfileTomlError,
    ProfileVersionConflict,
    UnsafeProfilePath,
)
from app.tables.profile import UserProfileRow
from domain.profile import (
    CandidateProfile,
    ProfilePatch,
    apply_profile_patch,
    profile_diff,
    profile_to_toml,
    sanitize_profile,
)
from test_identity_db import APP_ROLE, _app_role_session, _create_user, _sqlstate
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = {
    "health",
    "medical",
    "medications",
    "adhd",
    "autism",
    "stress_tolerance",
    "psych_traits",
    "psychological",
    "personality",
}
PROFILE_FIELDS = {
    "full_name",
    "headline",
    "seniority",
    "role_titles",
    "locations",
    "work_modes",
    "skills",
    "summary",
    "salary",
    "equity",
    "dealbreakers",
}


@pytest.fixture
async def profile_database(identity_database: str) -> AsyncIterator[str]:
    engine = create_async_engine(identity_database, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_profiles TO {APP_ROLE}")
            )
    finally:
        await engine.dispose()
    yield identity_database


def _toml_path(data_dir: Path, user_id: UUID) -> Path:
    return data_dir / str(user_id) / "profile.toml"


def _backup_path(data_dir: Path, user_id: UUID) -> Path:
    return data_dir / str(user_id) / "profile.bak.toml"


def _assert_no_forbidden(value: object) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            assert str(key).lower() not in FORBIDDEN
            assert str(key).lower() not in {f"{name}_traits" for name in FORBIDDEN}
            _assert_no_forbidden(item)
    elif isinstance(value, list):
        for item in value:
            _assert_no_forbidden(item)


def _profile_payload() -> dict[str, object]:
    return {
        "basics": {
            "full_name": "Synthetic Candidate",
            "headline": "Backend engineer",
            "health": {"conditions": ["private"], "medications": ["private"]},
            "personality": {"traits": ["private"]},
        },
        "preferences": {
            "role_titles": ["Backend Engineer", "Platform Engineer"],
            "locations": ["Tel Aviv", "Remote"],
            "work_modes": ["remote", "hybrid"],
            "dealbreakers": ["unpaid on-call"],
            "adhd": {"diagnosed": True},
        },
        "compensation": {
            "salary": {
                "minimum": 120000,
                "maximum": 180000,
                "currency": "USD",
                "period": "year",
            },
            "equity": {"minimum_percent": 0.25, "required": True},
        },
        "medical_history": {"medications": ["private"]},
        "psych_traits": {"stress_tolerance": 2, "autism": True},
        "skills": ["python", "postgres"],
    }


def test_profile_sanitizes_and_round_trips() -> None:
    sanitized = sanitize_profile(_profile_payload())
    document = sanitized.model_dump(mode="json")

    _assert_no_forbidden(document)
    assert set(document) == PROFILE_FIELDS
    assert document["full_name"] == "Synthetic Candidate"
    assert document["headline"] == "Backend engineer"
    assert document["role_titles"] == ["Backend Engineer", "Platform Engineer"]
    assert document["locations"] == ["Tel Aviv", "Remote"]
    assert document["work_modes"] == ["remote", "hybrid"]
    assert document["dealbreakers"] == ["unpaid on-call"]
    assert document["skills"] == ["python", "postgres"]
    assert document["salary"] == {
        "minimum": 120000,
        "maximum": 180000,
        "currency": "USD",
        "period": "year",
    }
    assert document["equity"] == {"minimum_percent": 0.25, "required": True}

    patch = ProfilePatch.model_validate({"salary": {"minimum": 150000}})
    updated = apply_profile_patch(sanitized, patch)
    assert updated.salary is not None
    assert updated.salary.minimum == 150000
    assert updated.salary.maximum == 180000
    assert updated.salary.currency == "USD"

    encoded = profile_to_toml(updated, version=3)
    assert "minimum = 150000" in encoded
    assert "version = 3" in encoded
    assert "health" not in encoded.lower()
    assert "adhd" not in encoded.lower()
    assert "private" not in encoded.lower()

    parsed = sanitize_profile(
        {
            "version": 3,
            "full_name": "Synthetic Candidate",
            "headline": "Backend engineer",
            "role_titles": ["Backend Engineer", "Platform Engineer"],
            "locations": ["Tel Aviv", "Remote"],
            "work_modes": ["remote", "hybrid"],
            "dealbreakers": ["unpaid on-call"],
            "skills": ["python", "postgres"],
            "salary": {
                "minimum": 150000,
                "maximum": 180000,
                "currency": "USD",
                "period": "year",
            },
            "equity": {"minimum_percent": 0.25, "required": True},
        }
    )
    assert parsed == updated


@pytest.mark.parametrize(
    "payload",
    [
        {"salary": {"minimum": 0, "currency": "USD"}},
        {"salary": {"minimum": -1, "currency": "USD"}},
        {"salary": {"minimum": 200000, "maximum": 100000, "currency": "USD"}},
        {"salary": {"minimum": 100000, "maximum": 0, "currency": "USD"}},
        {"salary": {"minimum": 100000, "currency": "usd"}},
        {"salary": {"minimum": 100000, "currency": "US"}},
        {"salary": {"minimum": 100000, "currency": "USDD"}},
        {"salary": {"minimum": 100000, "currency": "U1D"}},
        {"salary": {"minimum": "100000", "currency": "USD"}},
        {"salary": {"minimum": 100000, "maximum": 100000.5, "currency": "USD"}},
        {"salary": {"minimum": 100000, "currency": "USD", "period": "week"}},
        {"work_modes": ["teleport"]},
        {"work_modes": ["remote", "remote"]},
        {"work_modes": "remote"},
        {"seniority": "wizard"},
        {"equity": {"minimum_percent": 101}},
        {"equity": {"minimum_percent": -1}},
        {"equity": {"minimum_percent": float("nan")}},
        {"equity": {"minimum_percent": float("inf")}},
        {"role_titles": ["   "]},
        {"locations": ["bad\u0000place"]},
        {"unknown": True},
        {"expected_version": -1},
    ],
)
def test_profile_patch_rejects_invalid_values(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ProfilePatch.model_validate(payload)


def test_sanitize_rejects_invalid_known_values() -> None:
    with pytest.raises(ValidationError):
        sanitize_profile({"salary": {"minimum": 200000, "maximum": 100000, "currency": "USD"}})
    with pytest.raises(ValidationError):
        sanitize_profile({"work_modes": ["teleport"]})
    with pytest.raises(ValidationError):
        sanitize_profile({"salary": {"minimum": 100000, "currency": "usd"}})


async def test_profile_store_round_trips_salary_and_sanitized_backup(
    profile_database: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)
    sanitized = sanitize_profile(_profile_payload())

    with caplog.at_level(logging.DEBUG):
        created = await store.replace(user_id, sanitized, expected_version=None)

    assert created.version == 1
    assert created.profile.salary is not None
    assert created.profile.salary.minimum == 120000
    assert created.profile.work_modes == ["remote", "hybrid"]

    updated = await store.update(
        user_id, ProfilePatch.model_validate({"salary": {"minimum": 150000}}), expected_version=1
    )
    assert updated.version == 2
    assert updated.profile.salary is not None
    assert updated.profile.salary.minimum == 150000
    assert updated.profile.salary.maximum == 180000

    fetched = await store.get(user_id)
    assert fetched == updated

    mirror = _toml_path(data_dir, user_id)
    payload = mirror.read_text(encoding="utf-8")
    assert "minimum = 150000" in payload
    assert mirror.stat().st_mode & 0o777 == 0o600
    assert mirror.parent.stat().st_mode & 0o777 == 0o700
    assert "health" not in payload.lower()
    assert "adhd" not in payload.lower()
    assert "private" not in payload.lower()
    assert str(tmp_path) not in payload
    assert "private" not in caplog.text
    assert str(tmp_path) not in caplog.text

    async with session_scope() as session:
        row = await session.get(UserProfileRow, user_id)
    assert row is not None
    assert row.version == 2
    _assert_no_forbidden(row.document)
    assert row.document["salary"]["minimum"] == 150000
    assert "private" not in json.dumps(row.document).lower()


async def test_import_strips_traits_and_dry_run_is_a_no_op(
    profile_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)
    seeded = await store.replace(
        user_id,
        CandidateProfile.model_validate(
            {
                "full_name": "Synthetic Candidate",
                "headline": "Backend engineer",
                "salary": {"minimum": 100000, "currency": "USD"},
            }
        ),
        expected_version=None,
    )
    mirror = _toml_path(data_dir, user_id)
    before_bytes = mirror.read_bytes()
    async with session_scope() as session:
        row = await session.get(UserProfileRow, user_id)
    assert row is not None
    before_document = dict(row.document)

    imported_toml = """
        full_name = "Synthetic Candidate"
        headline = "Staff engineer"
        work_modes = ["remote"]
        dealbreakers = ["unpaid on-call"]

        [salary]
        minimum = 140000
        currency = "USD"
        period = "year"

        [health]
        conditions = ["private-health-value"]

        [personality]
        psych_traits = { stress_tolerance = 1, adhd = true }
        medications = ["private-medication"]
    """
    dry = await store.import_toml(user_id, imported_toml, dry_run=True)
    assert dry.dry_run is True
    assert dry.applied is False
    assert dry.version_before == seeded.version
    assert dry.version == seeded.version
    assert "headline" in dry.changed
    assert "salary" in dry.changed
    assert dry.diff["headline"]["from"] == "Backend engineer"
    assert dry.diff["headline"]["to"] == "Staff engineer"
    assert "private-health-value" not in json.dumps(dry.model_dump())

    assert mirror.read_bytes() == before_bytes
    async with session_scope() as session:
        unchanged = await session.get(UserProfileRow, user_id)
    assert unchanged is not None
    assert unchanged.document == before_document
    assert unchanged.version == seeded.version

    committed = await store.import_toml(
        user_id, imported_toml, dry_run=False, expected_version=seeded.version
    )
    assert committed.applied is True
    assert committed.version == seeded.version + 1
    assert committed.profile.headline == "Staff engineer"
    assert committed.profile.salary is not None
    assert committed.profile.salary.minimum == 140000

    fetched = await store.get(user_id)
    assert fetched.profile == committed.profile
    assert fetched.version == committed.version
    committed_payload = mirror.read_text(encoding="utf-8")
    assert "Staff engineer" in committed_payload
    assert "private-health-value" not in committed_payload
    assert "private-medication" not in committed_payload
    assert "stress_tolerance" not in committed_payload
    assert "adhd" not in committed_payload

    async with session_scope() as session:
        row = await session.get(UserProfileRow, user_id)
    assert row is not None
    _assert_no_forbidden(row.document)
    assert "private-health-value" not in json.dumps(row.document)


async def test_stale_import_conflict_preserves_newer_correction(
    profile_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)
    base = await store.update(
        user_id,
        ProfilePatch.model_validate({"headline": "First correction"}),
        expected_version=None,
    )
    newer = await store.update(
        user_id,
        ProfilePatch.model_validate({"headline": "Newer correction"}),
        expected_version=base.version,
    )
    assert newer.version == base.version + 1
    mirror = _toml_path(data_dir, user_id)
    newer_bytes = mirror.read_bytes()

    stale_toml = 'headline = "Stale overwrite"\n'
    with pytest.raises(ProfileVersionConflict) as conflict:
        await store.import_toml(user_id, stale_toml, dry_run=False, expected_version=base.version)
    assert conflict.value.expected == base.version
    assert conflict.value.current == newer.version

    after = await store.get(user_id)
    assert after == newer
    assert after.profile.headline == "Newer correction"
    assert mirror.read_bytes() == newer_bytes

    with pytest.raises(ProfileVersionConflict):
        await store.update(
            user_id,
            ProfilePatch.model_validate({"headline": "Stale patch"}),
            expected_version=base.version,
        )
    assert (await store.get(user_id)).profile.headline == "Newer correction"


async def test_profile_limits_invalid_toml_and_symlinks(
    profile_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)

    with pytest.raises(ProfileLimitError):
        await store.import_toml(user_id, 'full_name = "' + "x" * (64 * 1024) + '"', dry_run=True)

    with pytest.raises(ProfileTomlError):
        await store.import_toml(user_id, "this is not = valid = toml", dry_run=True)

    with pytest.raises(ProfileLimitError):
        await store.import_toml(user_id, "x" * (64 * 1024 + 1), dry_run=True)

    outside = tmp_path / "outside"
    outside.mkdir()
    data_dir.mkdir()
    (data_dir / str(user_id)).symlink_to(outside, target_is_directory=True)
    with pytest.raises(UnsafeProfilePath):
        await store.update(user_id, ProfilePatch.model_validate({"headline": "Engineer"}))
    assert list(outside.iterdir()) == []

    second = await _create_user()
    second_directory = data_dir / str(second)
    second_directory.mkdir()
    (second_directory / "profile.toml").symlink_to(outside / "stolen.toml")
    with pytest.raises(UnsafeProfilePath):
        await store.update(second, ProfilePatch.model_validate({"headline": "Engineer"}))
    assert not (outside / "stolen.toml").exists()

    symlinked_root = tmp_path / "linked-users"
    symlinked_root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(UnsafeProfilePath):
        ProfileStore(symlinked_root)

    with pytest.raises(UnsafeProfilePath):
        await store.get("../../etc/passwd")  # type: ignore[arg-type]


async def test_profile_mirror_failure_rolls_back_database(
    profile_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = await _create_user()
    store = ProfileStore(tmp_path / "users")

    def fail(*_: object, **__: object) -> None:
        raise OSError("simulated profile disk failure")

    monkeypatch.setattr(profile_store_module, "_atomic_write_toml", fail)
    with pytest.raises(OSError, match="simulated profile disk failure"):
        await store.update(user_id, ProfilePatch.model_validate({"headline": "Engineer"}))

    assert (await store.get(user_id)).version == 0
    async with session_scope() as session:
        rows = await session.scalar(select(func.count()).select_from(UserProfileRow))
    assert rows == 0


async def test_failed_update_restores_committed_mirror(
    profile_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)
    seeded = await store.update(
        user_id, ProfilePatch.model_validate({"headline": "Committed"}), expected_version=None
    )
    mirror = _toml_path(data_dir, user_id)
    committed_bytes = mirror.read_bytes()
    real_write = profile_store_module._atomic_write_toml
    calls = {"count": 0}

    def fail_once(*args: object, **kwargs: object) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError("simulated profile disk failure")
        real_write(*args, **kwargs)

    monkeypatch.setattr(profile_store_module, "_atomic_write_toml", fail_once)
    with pytest.raises(OSError, match="simulated profile disk failure"):
        await store.update(
            user_id,
            ProfilePatch.model_validate({"headline": "Rejected"}),
            expected_version=seeded.version,
        )

    restored = await store.get(user_id)
    assert restored == seeded
    assert restored.profile.headline == "Committed"
    assert mirror.read_bytes() == committed_bytes
    async with session_scope() as session:
        row = await session.get(UserProfileRow, user_id)
    assert row is not None
    assert row.version == seeded.version
    assert row.document["headline"] == "Committed"

    committed = await store.update(
        user_id, ProfilePatch.model_validate({"headline": "Next"}), expected_version=seeded.version
    )
    assert committed.version == seeded.version + 1
    assert committed.profile.headline == "Next"
    assert 'headline = "Next"' in mirror.read_text(encoding="utf-8")


async def test_second_write_preserves_previous_sanitized_backup(
    profile_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)
    first = await store.import_toml(
        user_id,
        """
        full_name = "Synthetic Candidate"
        headline = "First role"
        locations = ["Tel Aviv"]
        work_modes = ["remote"]
        dealbreakers = ["unpaid on-call"]

        [salary]
        minimum = 100000
        currency = "USD"

        [health]
        conditions = ["private-health-value"]

        [personality]
        psych_traits = { stress_tolerance = 1 }
        """,
        dry_run=False,
        expected_version=0,
    )
    assert first.version == 1
    backup = _backup_path(data_dir, user_id)
    assert not backup.exists(), "the first write must not create a backup"

    second = await store.update(
        user_id,
        ProfilePatch.model_validate({"headline": "Second role", "salary": {"minimum": 120000}}),
        expected_version=first.version,
    )
    assert second.version == 2

    assert backup.exists()
    assert backup.stat().st_mode & 0o777 == 0o600
    backup_text = backup.read_text(encoding="utf-8")
    parsed_backup = tomllib.loads(backup_text)
    assert parsed_backup["version"] == 1
    assert parsed_backup["headline"] == "First role"
    assert parsed_backup["salary"]["minimum"] == 100000
    assert "health" not in backup_text.lower()
    assert "psych_traits" not in backup_text.lower()
    assert "private-health-value" not in backup_text.lower()

    parsed_mirror = tomllib.loads(_toml_path(data_dir, user_id).read_text(encoding="utf-8"))
    assert parsed_mirror["version"] == 2
    assert parsed_mirror["headline"] == "Second role"
    assert parsed_mirror["salary"]["minimum"] == 120000


async def test_dry_run_and_first_write_create_no_backup(
    profile_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)

    dry = await store.import_toml(user_id, 'headline = "Dry run"\n', dry_run=True)
    assert dry.applied is False
    assert not _backup_path(data_dir, user_id).exists()
    assert not _toml_path(data_dir, user_id).exists()

    assert await store.set_backup_enabled(user_id, True) is True
    assert not _backup_path(data_dir, user_id).exists()
    first = await store.update(
        user_id, ProfilePatch.model_validate({"headline": "First"}), expected_version=0
    )
    assert first.version == 1
    assert not _backup_path(data_dir, user_id).exists()


async def test_stale_and_dry_run_leave_backup_and_mirror_untouched(
    profile_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)
    first = await store.update(
        user_id, ProfilePatch.model_validate({"headline": "First"}), expected_version=0
    )
    second = await store.update(
        user_id,
        ProfilePatch.model_validate({"headline": "Second"}),
        expected_version=first.version,
    )
    assert second.version == 2
    mirror = _toml_path(data_dir, user_id)
    backup = _backup_path(data_dir, user_id)
    mirror_bytes = mirror.read_bytes()
    backup_bytes = backup.read_bytes()

    dry = await store.import_toml(
        user_id, 'headline = "Dry replacement"\n', dry_run=True, expected_version=1
    )
    assert dry.applied is False
    assert mirror.read_bytes() == mirror_bytes
    assert backup.read_bytes() == backup_bytes

    with pytest.raises(ProfileVersionConflict):
        await store.update(
            user_id,
            ProfilePatch.model_validate({"headline": "Stale patch"}),
            expected_version=1,
        )
    with pytest.raises(ProfileVersionConflict):
        await store.import_toml(
            user_id, 'headline = "Stale import"\n', dry_run=False, expected_version=1
        )

    assert mirror.read_bytes() == mirror_bytes
    assert backup.read_bytes() == backup_bytes
    current = await store.get(user_id)
    assert current.version == 2
    assert current.profile.headline == "Second"
    assert tomllib.loads(backup_bytes.decode("utf-8"))["headline"] == "First"


async def test_failed_update_keeps_committed_mirror_and_valid_backup(
    profile_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)
    first = await store.update(
        user_id, ProfilePatch.model_validate({"headline": "First"}), expected_version=0
    )
    second = await store.update(
        user_id,
        ProfilePatch.model_validate({"headline": "Second"}),
        expected_version=first.version,
    )
    assert second.version == 2
    mirror = _toml_path(data_dir, user_id)
    backup = _backup_path(data_dir, user_id)
    mirror_bytes = mirror.read_bytes()
    backup_bytes = backup.read_bytes()

    def fail(*_: object, **__: object) -> None:
        raise OSError("simulated backup failure")

    monkeypatch.setattr(profile_store_module, "_atomic_write_backup", fail)
    with pytest.raises(OSError, match="simulated backup failure"):
        await store.update(
            user_id,
            ProfilePatch.model_validate({"headline": "Rejected"}),
            expected_version=second.version,
        )

    current = await store.get(user_id)
    assert current.version == 2
    assert current.profile.headline == "Second"
    assert mirror.read_bytes() == mirror_bytes
    assert backup.read_bytes() == backup_bytes
    assert tomllib.loads(mirror.read_text(encoding="utf-8"))["version"] == 2
    assert tomllib.loads(backup.read_text(encoding="utf-8"))["version"] == 1


async def test_raw_import_parse_guardrails_return_422(
    profile_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = create_app(Settings(database_url=profile_database), require_web=False, data_dir=data_dir)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
    ):
        huge_integer = "value = " + "9" * 5000
        deep_array = "value = " + "[" * 5000 + "]" * 5000
        deep_inline = "value = " + "{a = " * 40 + "1" + "}" * 40
        for document in (huge_integer, deep_array, deep_inline):
            guarded = await client.post("/api/profile", json={"toml": document})
            assert guarded.status_code == 422, document[:40]
            assert guarded.headers["cache-control"] == "no-store"
            assert "9" * 20 not in guarded.text
            assert "Traceback" not in guarded.text

        malformed_version = await client.post(
            "/api/profile",
            json={
                "toml": 'version = "secret-version-value"\nheadline = "x"',
                "dry_run": False,
            },
        )
        assert malformed_version.status_code == 422
        assert malformed_version.headers["cache-control"] == "no-store"
        assert "secret-version-value" not in malformed_version.text

        invalid_shape = await client.post(
            "/api/profile", json={"toml": 'headline = "x"', "unexpected": True}
        )
        assert invalid_shape.status_code == 422
        assert invalid_shape.headers["cache-control"] == "no-store"


async def test_export_limit_errors_return_422(
    profile_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "users"
    app = create_app(Settings(database_url=profile_database), require_web=False, data_dir=data_dir)

    async def over_limit(self: ProfileStore, user_id: UUID) -> tuple[str, int]:
        raise ProfileLimitError("serialized profile exceeds 64 KiB")

    monkeypatch.setattr(ProfileStore, "export_toml", over_limit)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
    ):
        raw = await client.get("/api/profile")
        assert raw.status_code == 422
        assert raw.headers["cache-control"] == "no-store"
        typed = await client.post("/api/settings/profile/export")
        assert typed.status_code == 422
        assert typed.headers["cache-control"] == "no-store"


async def test_import_uses_toml_version_as_expected_version_on_commit(
    profile_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = create_app(Settings(database_url=profile_database), require_web=False, data_dir=data_dir)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
    ):
        first = await client.put(
            "/api/settings/profile",
            json={"headline": "Version one", "expected_version": 0},
        )
        assert first.json()["version"] == 1
        second = await client.put(
            "/api/settings/profile",
            json={"headline": "Version two", "expected_version": 1},
        )
        assert second.json()["version"] == 2

        stale = await client.post(
            "/api/profile",
            json={"toml": 'version = 1\nheadline = "Stale from TOML"', "dry_run": False},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["expected_version"] == 1
        assert stale.json()["detail"]["current_version"] == 2
        assert (await client.get("/api/settings/profile")).json()["profile"][
            "headline"
        ] == "Version two"

        overridden = await client.post(
            "/api/profile",
            json={
                "toml": 'version = 1\nheadline = "Explicit body wins"',
                "dry_run": False,
                "expected_version": 2,
            },
        )
        assert overridden.status_code == 200
        assert overridden.json()["version"] == 3
        assert overridden.json()["profile"]["headline"] == "Explicit body wins"


async def test_mirror_failure_does_not_replace_previous_backup(
    profile_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)
    first = await store.update(
        user_id, ProfilePatch.model_validate({"headline": "First"}), expected_version=0
    )
    second = await store.update(
        user_id,
        ProfilePatch.model_validate({"headline": "Second"}),
        expected_version=first.version,
    )
    assert second.version == 2
    mirror = _toml_path(data_dir, user_id)
    backup = _backup_path(data_dir, user_id)
    mirror_bytes = mirror.read_bytes()
    backup_bytes = backup.read_bytes()

    def fail(*_: object, **__: object) -> None:
        raise OSError("simulated new mirror failure")

    monkeypatch.setattr(profile_store_module, "_atomic_write_toml", fail)
    with pytest.raises(OSError, match="simulated new mirror failure"):
        await store.update(
            user_id,
            ProfilePatch.model_validate({"headline": "Rejected"}),
            expected_version=second.version,
        )

    current = await store.get(user_id)
    assert current.version == 2
    assert current.profile.headline == "Second"
    assert mirror.read_bytes() == mirror_bytes
    assert backup.read_bytes() == backup_bytes
    assert tomllib.loads(backup.read_text(encoding="utf-8"))["version"] == 1


async def test_backup_opt_out_and_reenable_via_routes(
    profile_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = create_app(Settings(database_url=profile_database), require_web=False, data_dir=data_dir)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
    ):
        first = await client.put(
            "/api/settings/profile",
            json={
                "full_name": "Synthetic Candidate",
                "headline": "Backed up role",
                "salary": {"minimum": 100000, "currency": "USD"},
                "expected_version": 0,
            },
        )
        assert first.json()["version"] == 1
        second = await client.put(
            "/api/settings/profile",
            json={"salary": {"minimum": 120000}, "expected_version": 1},
        )
        assert second.json()["version"] == 2

        user_directory = next(path for path in data_dir.iterdir() if path.is_dir())
        backup = user_directory / "profile.bak.toml"
        mirror = user_directory / "profile.toml"
        assert backup.exists()
        assert tomllib.loads(backup.read_text(encoding="utf-8"))["version"] == 1
        mirror_bytes = mirror.read_bytes()

        disabled = await client.delete("/api/settings/profile/backup")
        assert disabled.status_code == 200
        assert disabled.json() == {"backup_enabled": False}
        assert not backup.exists()
        assert mirror.read_bytes() == mirror_bytes
        user_id = UUID(user_directory.name)
        async with session_scope() as session:
            row = await session.get(UserProfileRow, user_id)
        assert row is not None
        assert row.backup_enabled is False
        assert row.version == 2

        typed = await client.get("/api/settings/profile")
        assert set(typed.json()) == {"profile", "version"}
        assert typed.json()["version"] == 2

        cleared = await client.put(
            "/api/settings/profile",
            json={"full_name": None, "salary": None, "expected_version": 2},
        )
        assert cleared.status_code == 200
        assert cleared.json()["version"] == 3
        assert not backup.exists()
        assert "full_name" not in tomllib.loads(mirror.read_text(encoding="utf-8"))
        assert "salary" not in tomllib.loads(mirror.read_text(encoding="utf-8"))

        enabled = await client.put("/api/settings/profile/backup")
        assert enabled.status_code == 200
        assert enabled.json() == {"backup_enabled": True}
        assert backup.exists()
        async with session_scope() as session:
            row = await session.get(UserProfileRow, user_id)
        assert row is not None
        assert row.backup_enabled is True
        assert row.version == 3
        backup_document = tomllib.loads(backup.read_text(encoding="utf-8"))
        assert backup_document["version"] == 3
        assert "full_name" not in backup_document
        assert "salary" not in backup_document
        assert "health" not in backup.read_text(encoding="utf-8").lower()
        assert backup.stat().st_mode & 0o777 == 0o600
        assert (await client.get("/api/settings/profile")).json()["version"] == 3

        resumed = await client.put(
            "/api/settings/profile",
            json={"headline": "Next role", "expected_version": 3},
        )
        assert resumed.json()["version"] == 4
        assert tomllib.loads(backup.read_text(encoding="utf-8"))["version"] == 3
        assert tomllib.loads(backup.read_text(encoding="utf-8"))["headline"] == ("Backed up role")


def test_remove_file_fsyncs_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "users"
    user_id = uuid4()
    atomic_write_bytes(data_dir, user_id, "profile.bak.toml", b"value = 1\n")
    calls: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda descriptor: calls.append(descriptor))
    try:
        remove_file(data_dir, user_id, "profile.bak.toml")
    finally:
        monkeypatch.setattr(os, "fsync", real_fsync)
    assert calls, "remove_file must fsync the directory after unlink"
    assert not (data_dir / str(user_id) / "profile.bak.toml").exists()


async def test_profile_rows_are_rls_private(profile_database: str, tmp_path: Path) -> None:
    url = profile_database
    first = await _create_user()
    second = await _create_user()
    store = ProfileStore(tmp_path / "users")
    await store.update(first, ProfilePatch.model_validate({"headline": "First user"}))
    await store.update(second, ProfilePatch.model_validate({"headline": "Second user"}))

    assert (await store.get(first)).profile.headline == "First user"
    assert (await store.get(second)).profile.headline == "Second user"

    async with _app_role_session(url, first) as session:
        rows = (await session.scalars(select(UserProfileRow))).all()
        assert [row.user_id for row in rows] == [first]

    async with _app_role_session(url, second) as session:
        rows = (await session.scalars(select(UserProfileRow))).all()
        assert [row.user_id for row in rows] == [second]
        invisible = await session.execute(
            text("UPDATE user_profiles SET document = :document WHERE user_id = :user_id"),
            {"document": json.dumps({"headline": "hijacked"}), "user_id": str(first)},
        )
        assert invisible.rowcount == 0

    with pytest.raises(Exception) as cross_user_insert:
        async with _app_role_session(url, second) as session:
            session.add(UserProfileRow(user_id=first, document={}, version=0))
    assert _sqlstate(cross_user_insert.value) == "42501"

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            rls = (
                await connection.execute(
                    text(
                        "SELECT c.relrowsecurity, c.relforcerowsecurity "
                        "FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relname = 'user_profiles'"
                    )
                )
            ).one()
            policies = set(
                (
                    await connection.execute(
                        text(
                            "SELECT policyname, cmd FROM pg_policies "
                            "WHERE schemaname = 'public' AND tablename = 'user_profiles'"
                        )
                    )
                ).all()
            )
    finally:
        await engine.dispose()
    assert rls == (True, True)
    assert policies == {
        ("user_profiles_self", "ALL"),
        ("user_profiles_admin_delete", "DELETE"),
        ("user_profiles_erasure_owner", "ALL"),
    }

    assert (await store.get(first)).profile.headline == "First user"
    assert (await store.get(second)).profile.headline == "Second user"


def _alembic_config(url: str) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def _downgrade_to(url: str, revision: str) -> None:
    command.downgrade(_alembic_config(url), revision)


def _upgrade_to(url: str, revision: str) -> None:
    command.upgrade(_alembic_config(url), revision)


async def test_profile_migration_is_reversible(profile_database: str) -> None:
    url = profile_database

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
    assert {"users", "user_settings", "user_profiles"} <= tables

    await asyncio.to_thread(_downgrade_to, url, "0002_user_settings")
    revision, tables = await schema_state()
    assert revision == "0002_user_settings"
    assert "user_profiles" not in tables
    assert {"users", "user_settings"} <= tables

    await upgrade_head(url)
    revision, tables = await schema_state()
    assert revision == "0025_sources_closures"
    assert {"users", "user_settings", "user_profiles"} <= tables


async def _profile_columns(url: str) -> dict[str, tuple[str, str, str | None]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    text(
                        "SELECT column_name, data_type, is_nullable, column_default "
                        "FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = 'user_profiles'"
                    )
                )
            ).all()
    finally:
        await engine.dispose()
    return {row[0]: (row[1], row[2], row[3]) for row in rows}


async def _profile_and_settings_rows(
    url: str, user_id: UUID
) -> tuple[dict[str, object], int, dict[str, object]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            profile = (
                await connection.execute(
                    text("SELECT document, version FROM user_profiles WHERE user_id = :user_id"),
                    {"user_id": str(user_id)},
                )
            ).one()
            settings = (
                await connection.execute(
                    text("SELECT document FROM user_settings WHERE user_id = :user_id"),
                    {"user_id": str(user_id)},
                )
            ).one()
    finally:
        await engine.dispose()
    return profile[0], profile[1], settings[0]


async def test_profile_backup_migration_adds_and_drops_preference(
    profile_database: str,
) -> None:
    url = profile_database
    user_id = await _create_user()

    await asyncio.to_thread(_downgrade_to, url, "0003_profile")
    columns = await _profile_columns(url)
    assert "backup_enabled" not in columns, "0003 must not own the backup preference"

    async with session_scope() as session:
        await session.execute(
            text(
                "INSERT INTO user_settings (user_id, document) "
                "VALUES (:user_id, CAST(:document AS jsonb))"
            ),
            {"user_id": str(user_id), "document": json.dumps({"auto_pipeline": True})},
        )
        await session.execute(
            text(
                "INSERT INTO user_profiles (user_id, document, version) "
                "VALUES (:user_id, CAST(:document AS jsonb), 7)"
            ),
            {"user_id": str(user_id), "document": json.dumps({"headline": "Kept"})},
        )

    await asyncio.to_thread(_upgrade_to, url, "0004_profile_backup")
    columns = await _profile_columns(url)
    assert columns["backup_enabled"][0] == "boolean"
    assert columns["backup_enabled"][1] == "NO"
    assert columns["backup_enabled"][2] is not None
    assert "true" in str(columns["backup_enabled"][2]).lower()
    profile_document, version, settings_document = await _profile_and_settings_rows(url, user_id)
    assert profile_document == {"headline": "Kept"}
    assert version == 7
    assert settings_document == {"auto_pipeline": True}

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            backup_enabled = await connection.scalar(
                text("SELECT backup_enabled FROM user_profiles WHERE user_id = :user_id"),
                {"user_id": str(user_id)},
            )
    finally:
        await engine.dispose()
    assert backup_enabled is True

    await asyncio.to_thread(_downgrade_to, url, "0003_profile")
    columns = await _profile_columns(url)
    assert "backup_enabled" not in columns
    profile_document, version, settings_document = await _profile_and_settings_rows(url, user_id)
    assert profile_document == {"headline": "Kept"}
    assert version == 7
    assert settings_document == {"auto_pipeline": True}

    await asyncio.to_thread(_upgrade_to, url, "0004_profile_backup")
    columns = await _profile_columns(url)
    assert "backup_enabled" in columns
    profile_document, version, settings_document = await _profile_and_settings_rows(url, user_id)
    assert profile_document == {"headline": "Kept"}
    assert version == 7
    assert settings_document == {"auto_pipeline": True}


async def test_api_profile_typed_raw_and_identity(profile_database: str, tmp_path: Path) -> None:
    data_dir = tmp_path / "users"
    app = create_app(Settings(database_url=profile_database), require_web=False, data_dir=data_dir)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
    ):
        fresh = await client.get("/api/settings/profile")
        assert fresh.status_code == 200
        assert fresh.headers["cache-control"] == "no-store"
        assert fresh.json()["version"] == 0
        assert set(fresh.json()["profile"]) == PROFILE_FIELDS
        assert fresh.json()["profile"]["role_titles"] == []
        assert fresh.json()["profile"]["salary"] is None

        accepted = await client.put(
            "/api/settings/profile",
            json={
                "full_name": "Synthetic Candidate",
                "headline": "Backend engineer",
                "role_titles": ["Backend Engineer"],
                "locations": ["Tel Aviv"],
                "work_modes": ["remote"],
                "dealbreakers": ["unpaid on-call"],
                "salary": {
                    "minimum": 120000,
                    "maximum": 180000,
                    "currency": "USD",
                    "period": "year",
                },
                "equity": {"minimum_percent": 0.5, "required": True},
                "expected_version": 0,
                "health": {"conditions": ["private"]},
            },
        )
        assert accepted.status_code == 422
        assert accepted.headers["cache-control"] == "no-store"
        assert "private" not in accepted.text

        bad_mode = await client.put(
            "/api/settings/profile",
            json={"work_modes": ["secret-work-mode"], "expected_version": 0},
        )
        assert bad_mode.status_code == 422
        assert bad_mode.headers["cache-control"] == "no-store"
        assert "secret-work-mode" not in bad_mode.text

        accepted = await client.put(
            "/api/settings/profile",
            json={
                "headline": "Backend engineer",
                "role_titles": ["Backend Engineer"],
                "locations": ["Tel Aviv"],
                "work_modes": ["remote"],
                "dealbreakers": ["unpaid on-call"],
                "salary": {
                    "minimum": 120000,
                    "maximum": 180000,
                    "currency": "USD",
                    "period": "year",
                },
                "equity": {"minimum_percent": 0.5, "required": True},
                "expected_version": 0,
            },
        )
        assert accepted.status_code == 200
        version = accepted.json()["version"]
        assert version == 1
        assert accepted.json()["profile"]["salary"]["minimum"] == 120000
        assert str(data_dir) not in accepted.text

        stale = await client.put(
            "/api/settings/profile",
            json={"headline": "Stale", "expected_version": 0},
        )
        assert stale.status_code == 409
        assert stale.headers["cache-control"] == "no-store"

        exported = await client.post("/api/settings/profile/export")
        assert exported.status_code == 200
        assert exported.headers["cache-control"] == "no-store"
        assert exported.text.startswith("version = 1")
        assert "minimum = 120000" in exported.text
        assert "health" not in exported.text.lower()
        assert str(data_dir) not in exported.text

        dry = await client.post(
            "/api/settings/profile/import",
            json={"toml": exported.text.replace("120000", "140000")},
        )
        assert dry.status_code == 200
        assert dry.json()["dry_run"] is True
        assert dry.json()["applied"] is False
        assert dry.json()["version"] == 1
        assert dry.json()["diff"]["salary"]["to"]["minimum"] == 140000
        assert (await client.get("/api/settings/profile")).json()["version"] == 1

        committed = await client.post(
            "/api/settings/profile/import",
            json={
                "toml": exported.text.replace("120000", "140000"),
                "dry_run": False,
                "expected_version": 1,
            },
        )
        assert committed.status_code == 200
        assert committed.json()["applied"] is True
        assert committed.json()["version"] == 2
        assert committed.json()["profile"]["salary"]["minimum"] == 140000

        stale_import = await client.post(
            "/api/settings/profile/import",
            json={
                "toml": 'headline = "Stale overwrite"',
                "dry_run": False,
                "expected_version": 1,
            },
        )
        assert stale_import.status_code == 409
        assert (await client.get("/api/settings/profile")).json()["profile"]["salary"][
            "minimum"
        ] == 140000

        invalid = await client.post(
            "/api/settings/profile/import", json={"toml": "not = valid = toml"}
        )
        assert invalid.status_code == 422
        assert "not = valid" not in invalid.text

        oversized = await client.put(
            "/api/settings/profile",
            content=json.dumps({"summary": "x" * (64 * 1024)}).encode(),
            headers={"content-type": "application/json"},
        )
        assert oversized.status_code == 413
        assert oversized.headers["cache-control"] == "no-store"

        oversized_toml = await client.post(
            "/api/settings/profile/import",
            json={"toml": "x" * (64 * 1024 + 1)},
        )
        assert oversized_toml.status_code == 413

        async with session_scope() as session:
            row = await session.scalar(select(UserProfileRow))
        assert row is not None
        _assert_no_forbidden(row.document)
        assert "private" not in json.dumps(row.document)


async def test_raw_profile_routes_are_sanitized_and_safe(
    profile_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = create_app(Settings(database_url=profile_database), require_web=False, data_dir=data_dir)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
    ):
        fresh = await client.get("/api/profile")
        assert fresh.status_code == 200
        assert fresh.headers["cache-control"] == "no-store"
        assert fresh.headers["content-type"].startswith("application/toml")
        assert fresh.headers["x-profile-version"] == "0"
        fresh_document = tomllib.loads(fresh.text)
        assert fresh_document["version"] == 0
        assert fresh_document["role_titles"] == []

        raw = """
            full_name = "Synthetic Candidate"
            headline = "Raw route role"
            locations = ["Haifa"]
            work_modes = ["hybrid"]
            dealbreakers = ["unpaid on-call"]

            [salary]
            minimum = 110000
            currency = "USD"

            [health]
            conditions = ["raw-private-health"]

            [personality]
            psych_traits = { stress_tolerance = 2 }
        """
        dry = await client.post("/api/profile", json={"toml": raw})
        assert dry.status_code == 200
        assert dry.json()["dry_run"] is True
        assert dry.json()["applied"] is False
        assert dry.json()["version"] == 0
        assert dry.json()["diff"]["headline"]["to"] == "Raw route role"
        assert "raw-private-health" not in dry.text
        assert (await client.get("/api/settings/profile")).json()["version"] == 0
        assert not list(data_dir.glob("*/profile.bak.toml"))

        committed = await client.post(
            "/api/profile",
            json={"toml": raw, "dry_run": False, "expected_version": 0},
        )
        assert committed.status_code == 200
        assert committed.json()["applied"] is True
        assert committed.json()["version"] == 1
        assert committed.json()["profile"]["headline"] == "Raw route role"
        assert "raw-private-health" not in committed.text

        raw_after = await client.get("/api/profile")
        assert raw_after.status_code == 200
        assert raw_after.headers["x-profile-version"] == "1"
        parsed = tomllib.loads(raw_after.text)
        assert parsed["version"] == 1
        assert parsed["headline"] == "Raw route role"
        assert parsed["salary"]["minimum"] == 110000
        assert "health" not in raw_after.text.lower()
        assert "psych_traits" not in raw_after.text.lower()
        assert "raw-private-health" not in raw_after.text

        typed = await client.get("/api/settings/profile")
        assert typed.json()["version"] == 1
        assert typed.json()["profile"]["headline"] == "Raw route role"

        stale = await client.post(
            "/api/profile",
            json={"toml": 'headline = "Stale"', "dry_run": False, "expected_version": 0},
        )
        assert stale.status_code == 409
        assert stale.headers["cache-control"] == "no-store"

        invalid = await client.post("/api/profile", json={"toml": "not = valid = toml"})
        assert invalid.status_code == 422
        assert "not = valid" not in invalid.text

        oversized = await client.post(
            "/api/profile",
            content=json.dumps({"toml": "x" * (64 * 1024 + 1)}).encode(),
            headers={"content-type": "application/json"},
        )
        assert oversized.status_code == 413
        assert oversized.headers["cache-control"] == "no-store"


async def test_api_profile_requires_identity(profile_database: str, tmp_path: Path) -> None:
    settings = Settings(
        database_url=profile_database,
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("hireex.ai",),
        jwt_secret="profile-identity-secret-" + "s" * 32,
        data_dir=tmp_path / "users",
    )
    app = create_app(settings, require_web=False, data_dir=tmp_path / "users")
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://hireex.ai") as client,
    ):
        assert (await client.get("/api/settings/profile")).status_code == 401
        assert (
            await client.put("/api/settings/profile", json={"headline": "Engineer"})
        ).status_code == 401
        assert (await client.post("/api/settings/profile/export")).status_code == 401
        assert (
            await client.post("/api/settings/profile/import", json={"toml": 'headline = "x"'})
        ).status_code == 401
        assert (await client.get("/api/profile")).status_code == 401
        assert (
            await client.post("/api/profile", json={"toml": 'headline = "x"', "dry_run": False})
        ).status_code == 401
        assert (await client.delete("/api/settings/profile/backup")).status_code == 401
        assert (await client.put("/api/settings/profile/backup")).status_code == 401


async def test_profile_diff_is_meaningful() -> None:
    before = CandidateProfile.model_validate({"headline": "Old", "work_modes": ["onsite"]})
    after = CandidateProfile.model_validate(
        {"headline": "New", "work_modes": ["remote"], "salary": {"minimum": 1, "currency": "USD"}}
    )
    diff = profile_diff(before, after)
    assert set(diff) == {"headline", "work_modes", "salary"}
    assert diff["headline"] == {"from": "Old", "to": "New"}
    assert diff["salary"]["to"]["minimum"] == 1


async def test_profile_store_second_user_defaults_without_document(
    profile_database: str, tmp_path: Path
) -> None:
    first = await _create_user()
    second = await _create_user()
    store = ProfileStore(tmp_path / "users")
    await store.update(first, ProfilePatch.model_validate({"headline": "First"}))
    fresh = await store.get(second)
    assert fresh.profile == CandidateProfile()
    assert fresh.version == 0
    assert not _toml_path(tmp_path / "users", second).exists()


_ORIGINAL_SESSION_SCOPE = profile_store_module.session_scope
_thread_local = threading.local()


def _thread_aware_session_scope(*, user_id: UUID) -> object:
    database = getattr(_thread_local, "database", None)
    if database is None:
        return _ORIGINAL_SESSION_SCOPE(user_id=user_id)
    return database.session_scope(user_id=user_id)


def _update_in_thread(
    store: ProfileStore,
    user_id: UUID,
    patch: ProfilePatch,
    url: str,
    results: list[object],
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


async def test_profile_concurrent_updates_hold_advisory_lock(
    profile_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = profile_database
    user = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)
    real_write = profile_store_module._atomic_write_toml
    first_at_mirror = threading.Event()
    release = threading.Event()
    calls = {"count": 0}

    def held_write(*args: object, **kwargs: object) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            first_at_mirror.set()
            assert release.wait(timeout=30), "first profile mirror write was never released"
        real_write(*args, **kwargs)

    monkeypatch.setattr(profile_store_module, "session_scope", _thread_aware_session_scope)
    monkeypatch.setattr(profile_store_module, "_atomic_write_toml", held_write)

    results: list[object] = []
    errors: list[BaseException] = []
    first_thread = _update_in_thread(
        store,
        user,
        ProfilePatch.model_validate({"headline": "First"}),
        url,
        results,
        errors,
    )
    assert await asyncio.to_thread(first_at_mirror.wait, 10.0)
    second = asyncio.create_task(
        store.update(user, ProfilePatch.model_validate({"locations": ["Haifa"]}))
    )
    waited = True
    try:
        assert await _advisory_lock_waited(url)
    except AssertionError:
        waited = False
    finally:
        release.set()
    await asyncio.wait_for(asyncio.to_thread(first_thread.join, 30), timeout=35)
    await asyncio.wait_for(second, timeout=30)

    assert waited, "second update never waited for the per-user advisory lock"
    assert not errors
    final = await store.get(user)
    assert final.profile.headline == "First"
    assert final.profile.locations == ["Haifa"]
    assert final.version == 2


def _restore_backup_in_thread(
    store: ProfileStore,
    user_id: UUID,
    saved: str,
    url: str,
    errors: list[BaseException],
) -> threading.Thread:
    def target() -> None:
        database = Database(url)
        _thread_local.database = database

        async def run() -> None:
            try:
                await store._restore_backup(user_id, saved)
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


async def test_backup_restore_holds_lock_and_writer_sees_consistent_state(
    profile_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = profile_database
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    store = ProfileStore(data_dir)
    first = await store.update(
        user_id, ProfilePatch.model_validate({"headline": "First"}), expected_version=0
    )
    second = await store.update(
        user_id,
        ProfilePatch.model_validate({"headline": "Second"}),
        expected_version=first.version,
    )
    assert second.version == 2
    backup = _backup_path(data_dir, user_id)
    mirror = _toml_path(data_dir, user_id)
    saved_backup = backup.read_text(encoding="utf-8")
    assert tomllib.loads(saved_backup)["version"] == 1

    real_write = profile_store_module._atomic_write_backup
    at_restore = threading.Event()
    release_restore = threading.Event()
    calls = {"count": 0}

    def held_restore_write(*args: object, **kwargs: object) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            at_restore.set()
            assert release_restore.wait(timeout=30), "backup restore was never released"
        real_write(*args, **kwargs)

    monkeypatch.setattr(profile_store_module, "session_scope", _thread_aware_session_scope)
    monkeypatch.setattr(profile_store_module, "_atomic_write_backup", held_restore_write)

    restore_errors: list[BaseException] = []
    restore_thread = _restore_backup_in_thread(store, user_id, saved_backup, url, restore_errors)
    assert await asyncio.to_thread(at_restore.wait, 10.0)
    writer = asyncio.create_task(
        store.update(
            user_id,
            ProfilePatch.model_validate({"headline": "Writer"}),
            expected_version=second.version,
        )
    )
    waited = await _advisory_lock_waited(url)
    assert waited, "writer did not block while backup restore held the per-user lock"
    assert not writer.done()
    release_restore.set()
    await asyncio.wait_for(asyncio.to_thread(restore_thread.join, 30), timeout=35)
    updated = await asyncio.wait_for(writer, timeout=30)

    assert not restore_errors
    assert updated.version == 3
    committed = await store.get(user_id)
    assert committed.version == 3
    assert committed.profile.headline == "Writer"
    mirror_document = tomllib.loads(mirror.read_text(encoding="utf-8"))
    backup_document = tomllib.loads(backup.read_text(encoding="utf-8"))
    assert mirror_document["version"] == 3
    assert mirror_document["headline"] == "Writer"
    assert backup_document["version"] == 2
    assert backup_document["headline"] == "Second"


async def _advisory_lock_waited(url: str, *, timeout: float = 10.0) -> bool:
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
                return True
            await asyncio.sleep(0.05)
    finally:
        await engine.dispose()
    return False
