"""Subscription lifecycle against disposable PostgreSQL and synthetic publishers."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.pack_subscription import PackSubscriptionConfig
from app.services.actions import get_state, record_action, record_note
from app.services.pack_downloads import PackUnavailable
from app.services.pack_jobs import fetch_job_postings
from app.services.pack_subscriptions import PackSubscriptions
from app.settings_store import SettingsPatch, SettingsStore
from domain.packs.format import JobEntry
from test_discovery import _new_user
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database
from test_pack_index import EU_URL, INDEX_URL, NA_URL, Transport, pack, signed_index
from test_pack_jobs import Origin, _pointer, _postings

NOW = datetime(2026, 12, 12, 9, tzinfo=UTC)
URL = "/api/settings/pack-subscription"


def config(*, interval: int | None = None) -> PackSubscriptionConfig:
    return PackSubscriptionConfig(
        index_url=INDEX_URL, regions=["eu"], role_families=["engineering"], interval_hours=interval
    )


async def test_subscription_is_inactive_by_default_and_runs_only_when_due(
    discovery_database: str,
    tmp_path: Path,
) -> None:
    user = await _new_user()
    key = Ed25519PrivateKey.generate()
    packs = {EU_URL: pack(key, "eu"), NA_URL: pack(key, "na")}
    origin = Transport(signed_index(key, packs), packs)
    now = NOW
    store = SettingsStore(tmp_path)
    service = PackSubscriptions(store, download=origin, clock=lambda: now)
    assert await service.refresh(user) is None
    await service.configure(user, config(interval=4))
    assert (await service.refresh(user, scheduled=True)) is not None
    assert origin.requests == []
    now += timedelta(hours=4)
    result = await service.refresh(user, scheduled=True)
    assert result is not None
    assert origin.requests == [INDEX_URL, EU_URL]
    assert result.last_success_at == now
    assert result.pinned_publisher_key == key.public_key().public_bytes_raw().hex()
    assert (await store.get(user)).source_boards.greenhouse == ["synthetic-eu"]
    await service.refresh(user, scheduled=True)
    assert origin.requests == [INDEX_URL, EU_URL]
    await service.remove(user, keep_imported=True)
    assert await service.refresh(user) is None
    assert (await store.get(user)).source_boards.greenhouse == ["synthetic-eu"]
    assert origin.requests == [INDEX_URL, EU_URL]


async def test_subscription_remembers_success_after_unavailable_host_and_pauses_on_key_change(
    discovery_database: str,
    tmp_path: Path,
) -> None:
    user = await _new_user()
    key = Ed25519PrivateKey.generate()
    packs = {EU_URL: pack(key, "eu")}
    origin = Transport(signed_index(key, packs), packs)
    store = SettingsStore(tmp_path)
    service = PackSubscriptions(store, download=origin, clock=lambda: NOW)
    await service.configure(user, config())
    first = await service.refresh(user)
    assert first is not None

    async def unavailable(_url: str, _limit: int) -> bytes:
        raise PackUnavailable("Publisher unavailable")

    later = NOW + timedelta(hours=1)
    failure = await PackSubscriptions(store, download=unavailable, clock=lambda: later).refresh(
        user
    )
    assert failure is not None
    assert failure.last_success_at == first.last_success_at
    assert failure.last_error and not failure.paused

    other_key = Ed25519PrivateKey.generate()
    other_packs = {EU_URL: pack(other_key, "eu", [])}
    rotated = Transport(signed_index(other_key, other_packs), other_packs)
    service = PackSubscriptions(store, download=rotated, clock=lambda: later)
    paused = await service.refresh(user)
    assert paused is not None and paused.paused
    assert paused.last_success_at == NOW
    assert paused.pinned_publisher_key == first.pinned_publisher_key
    assert rotated.requests == [INDEX_URL]
    await service.refresh(user)
    assert rotated.requests == [INDEX_URL]
    assert (await store.get(user)).source_boards.greenhouse == ["synthetic-eu"]


async def test_bad_second_pack_never_imports_first_pack(
    discovery_database: str,
    tmp_path: Path,
) -> None:
    user = await _new_user()
    key = Ed25519PrivateKey.generate()
    packs = {EU_URL: pack(key, "eu"), NA_URL: pack(key, "na")}
    index = signed_index(key, packs)
    packs[NA_URL] = packs[NA_URL][:-1] + b" "
    origin = Transport(index, packs)
    store = SettingsStore(tmp_path)
    service = PackSubscriptions(store, download=origin, clock=lambda: NOW)
    before = await store.get(user)
    await service.configure(
        user,
        PackSubscriptionConfig(
            index_url=INDEX_URL,
            regions=["eu", "na"],
            role_families=["engineering"],
        ),
    )
    result = await service.refresh(user)
    assert result is not None and result.paused
    assert result.last_success_at is None and "size or hash" in (result.last_error or "")
    assert origin.requests == [INDEX_URL, EU_URL, NA_URL]
    after = await store.get(user)
    assert after.source_boards == before.source_boards
    assert after.sources == before.sources
    assert await _postings(user) == []


async def test_remove_archives_only_subscription_jobs_without_personal_state(
    discovery_database: str,
    tmp_path: Path,
) -> None:
    user = await _new_user()
    other = await _new_user()
    key = Ed25519PrivateKey.generate()
    packs = {
        EU_URL: pack(
            key,
            "eu",
            [
                {"kind": "source", "adapter": "greenhouse", "slug": "synthetic-eu"},
                _pointer().model_dump(),
                _pointer(job_id=10101).model_dump(),
                _pointer("Synthetic-1", 102).model_dump(),
            ],
        )
    }
    origin = Transport(signed_index(key, packs), packs)
    store = SettingsStore(tmp_path)
    await store.update(user, SettingsPatch(source_boards={"greenhouse": ["synthetic-manual"]}))

    async def read_jobs(entries: list[JobEntry]):
        return await fetch_job_postings(entries, registry_factory=Origin().registry)

    service = PackSubscriptions(store, download=origin, read_jobs=read_jobs, clock=lambda: NOW)
    await service.configure(user, config())
    refreshed = await service.refresh(user)
    assert refreshed is not None and refreshed.last_success_at == NOW
    rows = {row.title: row for row in await _postings(user)}
    untouched = rows["Origin title 101"].id
    noted = rows["Origin title 10101"].id
    saved = rows["Origin title 102"].id
    assert set(refreshed.managed_job_ids) == {untouched, noted, saved}
    async with session_scope(user_id=user) as session:
        await record_note(session, user_id=user, posting_id=noted, note="Synthetic review note")
        await record_action(session, user_id=user, posting_id=saved, action="saved")
    assert await service.get(other) is None
    await service.remove(user, keep_imported=False)
    assert (await store.get(user)).source_boards.greenhouse == ["synthetic-manual"]
    assert not (await store.get(user)).sources.greenhouse
    async with session_scope(user_id=user) as session:
        assert (await get_state(session, user_id=user, posting_id=untouched)).archived
        kept = await get_state(session, user_id=user, posting_id=noted)
        assert not kept.archived and kept.note == "Synthetic review note"
        kept_status = await get_state(session, user_id=user, posting_id=saved)
        assert not kept_status.archived and kept_status.action == "saved"
    async with session_scope(user_id=other) as session:
        assert not (await get_state(session, user_id=other, posting_id=untouched)).archived


async def test_manual_remove_and_readd_transfers_board_ownership(
    discovery_database: str,
    tmp_path: Path,
) -> None:
    user = await _new_user()
    key = Ed25519PrivateKey.generate()
    packs = {EU_URL: pack(key, "eu")}
    origin = Transport(signed_index(key, packs), packs)
    store = SettingsStore(tmp_path)
    service = PackSubscriptions(store, download=origin, clock=lambda: NOW)
    await service.configure(user, config())
    await service.refresh(user)
    await store.update(user, SettingsPatch(source_boards={"greenhouse": []}))
    await store.update(user, SettingsPatch(source_boards={"greenhouse": ["synthetic-eu"]}))
    await service.refresh(user)
    await service.remove(user, keep_imported=False)
    settings = await store.get(user)
    assert settings.source_boards.greenhouse == ["synthetic-eu"]
    assert not settings.sources.greenhouse


async def test_subscription_settings_api_requires_explicit_configuration(
    discovery_database: str,
    tmp_path: Path,
) -> None:
    app = create_app(Settings(database_url=discovery_database), data_dir=tmp_path)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        status = await client.get(URL)
        assert status.status_code == 200
        assert status.json() is None
        assert status.headers["cache-control"] == "no-store"
        assert (await client.post(f"{URL}/refresh")).json() is None
        invalid = config().model_dump() | {"index_url": "http://publisher.example.invalid/index"}
        assert (await client.put(URL, json=invalid)).status_code == 422
        saved = await client.put(URL, json=config().model_dump())
        assert saved.status_code == 200
        assert saved.json()["last_success_at"] is None
        assert "managed_job_ids" not in saved.json()
        assert "pack_subscription" not in (await client.get("/api/settings")).json()
        original = (await client.get("/api/settings")).json()["source_boards"]["greenhouse"]
        current = await client.put(
            "/api/settings",
            json={
                "source_boards": {"greenhouse": ["synthetic-imported"]},
            },
        )
        assert current.status_code == 200
        outdated = await client.put(
            "/api/settings",
            json={
                "source_boards": {"greenhouse": ["synthetic-manual"]},
                "source_board_baseline": {"greenhouse": original},
            },
        )
        assert outdated.status_code == 409
        refreshed = (await client.get("/api/settings")).json()["source_boards"]["greenhouse"]
        assert refreshed == ["synthetic-imported"]
        rebased = await client.put(
            "/api/settings",
            json={
                "source_boards": {"greenhouse": ["synthetic-imported", "synthetic-manual"]},
                "source_board_baseline": {"greenhouse": refreshed},
            },
        )
        assert rebased.status_code == 200
        assert (await client.request("DELETE", URL, json={})).status_code == 422
        assert (
            await client.request("DELETE", URL, json={"keep_imported": True})
        ).status_code == 204
        assert (await client.get(URL)).json() is None
