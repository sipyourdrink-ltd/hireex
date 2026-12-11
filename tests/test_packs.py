"""Acceptance checks for exchanging public company board lists."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from app.db import close_database, configure_database, session_scope
from app.services.discovery import source_requests
from app.settings_store import MAX_BOARD_TOKENS, SettingsPatch, SettingsStore, UserSettings
from app.tables.identity import User
from domain.sources import FetchRequest
from test_discovery import FakeClock, FakeRegistry, _new_user, _service
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database


async def cli(root: Path, database: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HIREEX_DATABASE_URL": database, "HIREEX_DATA_DIR": str(root)}
    return await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "domain.packs", "--state", str(root / "pack-state"), *args],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def output(run: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


async def export_pack(root: Path, database: str, user: UUID, path: Path, *args: str) -> str:
    result = output(
        await cli(
            root,
            database,
            "export",
            "--user",
            str(user),
            "--output",
            str(path),
            "--region",
            "eu",
            "--role-family",
            "engineering",
            "--language",
            "en",
            *args,
        )
    )
    return result["key_id"]


async def seeded_store(root: Path, user: UUID) -> SettingsStore:
    store = SettingsStore(root)
    await store.update(
        user,
        SettingsPatch(
            sources={"greenhouse": True, "lever": True, "ashby": False},
            source_boards={
                "greenhouse": ["synthetic-labs", "synthetic-works"],
                "lever": ["synthetic-studio"],
                "ashby": ["synthetic-disabled"],
            },
        ),
    )
    return store


def signed_entries(entries: list[dict[str, str]]) -> tuple[dict[str, Any], str]:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from domain.packs.format import build_pack

    pack = build_pack(
        Ed25519PrivateKey.generate(),
        {"region": "eu", "role_family": "engineering", "language": "en"},
        entries,
    )
    return pack, pack["publisher"]["key_id"]


async def test_pack_round_trip_reaches_shipped_discovery(
    discovery_database: str, tmp_path: Path
) -> None:
    publisher = await _new_user()
    subscriber = await _new_user()
    store = await seeded_store(tmp_path, publisher)
    path = tmp_path / "sources.json"
    key_id = await export_pack(
        tmp_path, discovery_database, publisher, path, "--select", "greenhouse:synthetic-labs"
    )

    before = await store.get(subscriber)
    preview = output(
        await cli(tmp_path, "unconfigured", "import", str(path), "--user", str(subscriber))
    )
    assert preview["key_id"] == key_id
    assert preview["valid"] == 1
    assert await store.get(subscriber) == before
    assert not store.mirror_path(subscriber).exists()

    result = output(
        await cli(
            tmp_path,
            discovery_database,
            "import",
            str(path),
            "--user",
            str(subscriber),
            "--confirm",
            key_id,
        )
    )
    assert result["added"] == 1
    current = await store.get(subscriber)
    assert current.source_boards.greenhouse == ["synthetic-labs"]
    assert current.source_boards.lever == []
    assert current.sources.greenhouse is True
    clock = FakeClock()
    registry = FakeRegistry(clock)
    discovery = _service(store, clock, registry)
    run = await discovery.start(subscriber)
    await discovery.execute(subscriber, run.id)
    assert registry.requests == [FetchRequest(source="greenhouse", slug="synthetic-labs")]
    repeat = output(
        await cli(
            tmp_path,
            discovery_database,
            "import",
            str(path),
            "--user",
            str(subscriber),
            "--confirm",
            key_id,
        )
    )
    assert repeat["added"] == 0
    assert repeat["already_present"] == 1
    assert await store.get(subscriber) == current


async def test_pack_import_rejects_a_one_byte_change_without_writes(
    discovery_database: str, tmp_path: Path
) -> None:
    publisher = await _new_user()
    subscriber = await _new_user()
    store = await seeded_store(tmp_path, publisher)
    path = tmp_path / "tampered.json"
    key_id = await export_pack(tmp_path, discovery_database, publisher, path)
    path.write_bytes(path.read_bytes().replace(b"synthetic-labs", b"synthetic-labt", 1))
    run = await cli(
        tmp_path,
        discovery_database,
        "import",
        str(path),
        "--user",
        str(subscriber),
        "--confirm",
        key_id,
    )
    assert run.returncode != 0
    assert "signature" in run.stderr.lower()
    assert not store.mirror_path(subscriber).exists()
    assert (await store.get(subscriber)).source_boards.greenhouse == []


async def test_pack_import_counts_invalid_entries_and_honors_board_limit(
    discovery_database: str, tmp_path: Path
) -> None:
    user = await _new_user()
    store = SettingsStore(tmp_path)
    existing = [f"synthetic-{i}" for i in range(MAX_BOARD_TOKENS)]
    await store.update(user, SettingsPatch(source_boards={"lever": existing}))
    pack, key_id = signed_entries(
        [
            {"kind": "source", "adapter": "unknown", "slug": "synthetic-labs"},
            {"kind": "source", "adapter": "greenhouse", "slug": "bad/slug"},
            {"kind": "source", "adapter": "greenhouse", "slug": " bad "},
            {"kind": "source", "adapter": "greenhouse", "slug": "not.a.greenhouse.board"},
            {"kind": "source", "adapter": "greenhouse", "slug": ""},
            {"kind": "source", "adapter": "greenhouse", "slug": "synthetic-works"},
            {"kind": "source", "adapter": "lever", "slug": "synthetic-over-limit"},
        ]
    )
    path = tmp_path / "mixed.json"
    path.write_text(json.dumps(pack), encoding="utf-8")
    result = output(
        await cli(tmp_path, discovery_database, "import", str(path), "--confirm", key_id)
    )
    assert result["skipped"] == 5
    assert result["over_limit"] == 1
    assert result["added"] == 1
    settings = await store.get(user)
    assert settings.source_boards.greenhouse == ["synthetic-works"]
    assert settings.source_boards.lever == existing


async def test_pack_exports_only_public_fields_and_keeps_local_key_private(
    discovery_database: str, tmp_path: Path
) -> None:
    user = await _new_user()
    await seeded_store(tmp_path, user)
    path = tmp_path / "public.json"
    key_id = await export_pack(tmp_path, discovery_database, user, path, "--adapter", "lever")
    pack = json.loads(path.read_bytes())
    assert set(pack) == {"format", "created", "scope", "publisher", "entries", "signature"}
    assert set(pack["publisher"]) == {"key_id", "public_key"}
    assert set(pack["scope"]) == {"region", "role_family", "language"}
    assert pack["entries"] == [{"kind": "source", "adapter": "lever", "slug": "synthetic-studio"}]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    state = tmp_path / "pack-state"
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    private_files = list(state.iterdir())
    assert len(private_files) == 1
    assert stat.S_IMODE(private_files[0].stat().st_mode) == 0o600
    assert private_files[0].read_bytes().hex().encode() not in path.read_bytes()
    inspection = output(await cli(tmp_path, "unconfigured", "inspect", str(path)))
    assert inspection["key_id"] == key_id
    assert inspection["scope"] == pack["scope"]
    assert inspection["valid"] == 1
    original = path.read_bytes()
    retry = await cli(
        tmp_path,
        discovery_database,
        "export",
        "--user",
        str(user),
        "--output",
        str(path),
        "--region",
        "eu",
        "--role-family",
        "engineering",
        "--language",
        "en",
    )
    assert retry.returncode != 0
    assert path.read_bytes() == original


def test_unused_pack_feature_adds_no_discovery_request() -> None:
    assert source_requests(UserSettings()) == ([], [])


def test_pack_modules_do_not_import_http_clients() -> None:
    blocked = ("httpx", "requests", "aiohttp", "urllib.request", "http.client", "socket")
    modules = list((Path(__file__).resolve().parents[1] / "domain" / "packs").glob("*.py"))
    assert modules
    for module in modules:
        tree = ast.parse(module.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
            else:
                continue
            assert not any(
                name == banned or name.startswith(f"{banned}.")
                for name in names
                for banned in blocked
            ), module


async def test_pack_user_lookup_checks_all_users_under_lite_runtime_role(
    discovery_database: str,
) -> None:
    from domain.packs.format import PackError
    from domain.packs.sources import resolve_user

    async with session_scope() as session:
        owner = User(is_owner=True)
        session.add(owner)
        await session.flush()
        owner_id = owner.id
    await close_database()
    configure_database(discovery_database, runtime_role="hireex_app")
    assert await resolve_user(None) == owner_id

    await close_database()
    configure_database(discovery_database)
    member_id = await _new_user()
    await close_database()
    configure_database(discovery_database, runtime_role="hireex_app")
    with pytest.raises(PackError, match="Supply --user UUID"):
        await resolve_user(None)
    assert await resolve_user(member_id) == member_id


async def test_pack_counts_unhandled_host_without_adding_it(
    discovery_database: str, tmp_path: Path
) -> None:
    user = await _new_user()
    pack, key_id = signed_entries(
        [
            {
                "kind": "source",
                "adapter": "greenhouse",
                "slug": "https://unused.example.invalid/jobs",
            },
            {"kind": "source", "adapter": "greenhouse", "slug": "synthetic-labs"},
        ]
    )
    path = tmp_path / "sources.json"
    path.write_text(json.dumps(pack), encoding="utf-8")
    result = output(
        await cli(
            tmp_path,
            discovery_database,
            "import",
            str(path),
            "--user",
            str(user),
            "--confirm",
            key_id,
        )
    )
    assert result["skipped"] == 1
    assert result["added"] == 1
    settings = await SettingsStore(tmp_path).get(user)
    requests, _ = source_requests(settings)
    assert requests == [FetchRequest(source="greenhouse", slug="synthetic-labs")]


async def test_pack_rejects_private_or_unknown_fields_before_writes(
    discovery_database: str, tmp_path: Path
) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from domain.packs.format import build_pack, canonical

    user = await _new_user()
    store = await seeded_store(tmp_path, user)
    before = await store.get(user)
    mirror = store.mirror_path(user).read_bytes()
    signer = Ed25519PrivateKey.generate()
    pack = build_pack(
        signer,
        {"region": "eu", "role_family": "engineering", "language": "en"},
        [
            {"kind": "source", "adapter": "greenhouse", "slug": "synthetic-extra"},
            {"kind": "source", "adapter": "lever", "slug": "synthetic-second"},
        ],
    )
    del pack["signature"]
    pack["entries"][1]["note"] = "private fixture text"
    pack["signature"] = signer.sign(canonical(pack)).hex()
    path = tmp_path / "unknown-field.json"
    path.write_bytes(canonical(pack))

    run = await cli(
        tmp_path,
        discovery_database,
        "import",
        str(path),
        "--user",
        str(user),
        "--confirm",
        pack["publisher"]["key_id"],
    )
    assert run.returncode == 2
    assert "unknown field" in run.stderr
    assert "private fixture text" not in run.stderr
    assert await store.get(user) == before
    assert store.mirror_path(user).read_bytes() == mirror


@pytest.mark.parametrize("malformed", ["truncated", "bad_utf8", "repeated_key"])
async def test_pack_stops_on_truncation_without_partial_writes(
    discovery_database: str, tmp_path: Path, malformed: str
) -> None:
    user = await _new_user()
    store = await seeded_store(tmp_path, user)
    before = await store.get(user)
    mirror = store.mirror_path(user).read_bytes()
    pack, key_id = signed_entries(
        [
            {"kind": "source", "adapter": "greenhouse", "slug": "synthetic-extra"},
            {"kind": "source", "adapter": "lever", "slug": "synthetic-second"},
        ]
    )
    encoded = json.dumps(pack).encode()
    if malformed == "truncated":
        encoded = encoded[:-30]
    elif malformed == "bad_utf8":
        encoded = encoded.replace(b"synthetic-second", b"synthetic-\xff")
    else:
        encoded = encoded.replace(b'"scope": {', b'"scope": {}, "scope": {', 1)
    path = tmp_path / "bad-format.json"
    path.write_bytes(encoded)

    run = await cli(
        tmp_path,
        discovery_database,
        "import",
        str(path),
        "--user",
        str(user),
        "--confirm",
        key_id,
    )
    assert run.returncode == 2
    assert "Pack" in run.stderr
    assert "Traceback" not in run.stderr
    assert await store.get(user) == before
    assert store.mirror_path(user).read_bytes() == mirror


async def test_pack_confirm_requires_the_verified_publishers_key(
    discovery_database: str, tmp_path: Path
) -> None:
    user = await _new_user()
    pack, _ = signed_entries(
        [
            {"kind": "source", "adapter": "greenhouse", "slug": "synthetic-labs"},
        ]
    )
    _, other_key_id = signed_entries([])
    path = tmp_path / "sources.json"
    path.write_text(json.dumps(pack), encoding="utf-8")

    run = await cli(
        tmp_path,
        discovery_database,
        "import",
        str(path),
        "--user",
        str(user),
        "--confirm",
        other_key_id,
    )
    assert run.returncode == 2
    assert "Confirmation does not match" in run.stderr
    store = SettingsStore(tmp_path)
    assert (await store.get(user)).source_boards.greenhouse == []
    assert not store.mirror_path(user).exists()
