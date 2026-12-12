"""Subscription lifecycle against disposable PostgreSQL and synthetic publishers."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.pack_subscription import PackSubscription, PackSubscriptionConfig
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


async def import_first_pack(service: PackSubscriptions, user: UUID) -> PackSubscription:
    preview = await service.refresh(user)
    assert preview is not None
    assert preview.pending_publisher_key is not None and preview.pending_preview_id is not None
    result = await service.refresh(
        user,
        confirm_publisher_key=preview.pending_publisher_key,
        preview_id=preview.pending_preview_id,
    )
    assert result is not None
    return result


async def test_subscription_is_inactive_by_default_and_requires_manual_confirmation(
    discovery_database: str,
    tmp_path: Path,
) -> None:
    user = await _new_user()
    key = Ed25519PrivateKey.generate()
    packs = {
        EU_URL: pack(
            key,
            "eu",
            [
                {"kind": "source", "adapter": "greenhouse", "slug": "synthetic-eu"},
                _pointer().model_dump(),
            ],
        ),
        NA_URL: pack(key, "na"),
    }
    origin = Transport(signed_index(key, packs), packs)
    jobs = Origin()

    async def read_jobs(entries: list[JobEntry]):
        return await fetch_job_postings(entries, registry_factory=jobs.registry)

    now = NOW
    store = SettingsStore(tmp_path)
    service = PackSubscriptions(store, download=origin, read_jobs=read_jobs, clock=lambda: now)
    assert await service.refresh(user) is None
    await service.configure(user, config(interval=4))
    assert (await service.refresh(user, scheduled=True)) is not None
    assert origin.requests == []
    now += timedelta(hours=4)
    await service.refresh(user, scheduled=True)
    assert origin.requests == []
    assert jobs.requests == []
    before = await store.get(user)

    preview = await service.refresh(user)
    assert preview is not None
    public_key = key.public_key().public_bytes_raw().hex()
    assert preview.pending_publisher_key == public_key
    assert preview.pending_preview_id is not None
    assert preview.pinned_publisher_key is None
    assert preview.last_success_at is None
    assert (await service.get(user)) == preview
    now += timedelta(hours=4)
    assert await service.refresh(user, scheduled=True) == preview
    assert origin.requests == [INDEX_URL]
    assert jobs.requests == []
    after = await store.get(user)
    assert after.source_boards == before.source_boards
    assert after.sources == before.sources
    assert await _postings(user) == []

    result = await service.refresh(
        user, confirm_publisher_key=public_key, preview_id=preview.pending_preview_id
    )
    assert result is not None
    assert origin.requests == [INDEX_URL, INDEX_URL, EU_URL]
    assert result.last_success_at == now
    assert result.pinned_publisher_key == public_key
    assert result.pending_publisher_key is None
    assert result.pending_preview_id is None
    assert (await store.get(user)).source_boards.greenhouse == ["synthetic-eu"]
    assert len(await _postings(user)) == 1
    assert jobs.requests

    await service.refresh(user)
    expected = [INDEX_URL, INDEX_URL, EU_URL, INDEX_URL, EU_URL]
    await service.refresh(user, scheduled=True)
    assert origin.requests == expected
    now += timedelta(hours=4)
    scheduled = await service.refresh(user, scheduled=True)
    assert scheduled is not None and scheduled.last_success_at == now
    expected += [INDEX_URL, EU_URL]
    assert origin.requests == expected
    assert len(await _postings(user)) == 1
    await service.remove(user, keep_imported=True)
    assert await service.refresh(user) is None
    assert (await store.get(user)).source_boards.greenhouse == ["synthetic-eu"]
    assert origin.requests == expected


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
    first = await import_first_pack(service, user)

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
    result = await import_first_pack(service, user)
    assert not result.paused
    assert result.pinned_publisher_key is None
    assert result.pending_publisher_key is None and result.pending_preview_id is None
    assert result.last_success_at is None and "size or hash" in (result.last_error or "")
    assert origin.requests == [INDEX_URL, INDEX_URL, EU_URL, NA_URL]
    after = await store.get(user)
    assert after.source_boards == before.source_boards
    assert after.sources == before.sources
    assert await _postings(user) == []
    packs[NA_URL] = pack(key, "na")
    corrected = Transport(signed_index(key, packs), packs)
    result = await import_first_pack(PackSubscriptions(store, download=corrected), user)
    assert result.last_success_at is not None and result.last_error is None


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
    refreshed = await import_first_pack(service, user)
    assert refreshed.last_success_at == NOW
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
    await import_first_pack(service, user)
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


async def test_subscription_api_rejects_stale_and_duplicate_confirmations(
    discovery_database: str,
    tmp_path: Path,
) -> None:
    app = create_app(Settings(database_url=discovery_database), data_dir=tmp_path)
    store = SettingsStore(tmp_path)
    key = Ed25519PrivateKey.generate()
    public_key = key.public_key().public_bytes_raw().hex()
    packs = {EU_URL: pack(key, "eu")}
    publisher = Transport(signed_index(key, packs), packs)
    app.state.pack_subscriptions = PackSubscriptions(store, download=publisher)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:

        async def confirm(key: str, preview_id: str) -> httpx.Response:
            return await client.post(
                f"{URL}/refresh", json={"confirm_publisher_key": key, "preview_id": preview_id}
            )

        async def preview() -> str:
            response = await client.post(f"{URL}/refresh")
            assert response.status_code == 200
            status = response.json()
            assert status["pinned_publisher_key"] is None
            assert status["pending_publisher_key"] == public_key
            assert status["pending_preview_id"] is not None
            return status["pending_preview_id"]

        assert (await client.delete(f"{URL}/preview")).json() is None
        assert (await confirm(public_key, str(uuid4()))).status_code == 409
        assert (await client.put(URL, json=config().model_dump())).status_code == 200
        assert (await confirm(public_key, str(uuid4()))).status_code == 409
        first_id = await preview()
        unchanged = await client.put(URL, json=config().model_dump())
        assert unchanged.json()["pending_preview_id"] == first_id
        assert (await confirm("0" * 64, first_id)).status_code == 409

        cancelled = await client.delete(f"{URL}/preview")
        assert cancelled.status_code == 200
        assert cancelled.json()["pending_publisher_key"] is None
        assert cancelled.json()["pending_preview_id"] is None
        assert (await confirm(public_key, first_id)).status_code == 409
        second_id = await preview()
        assert second_id != first_id
        assert (await confirm(public_key, first_id)).status_code == 409

        changed = await client.put(URL, json=config(interval=4).model_dump())
        assert changed.json()["pending_preview_id"] is None
        assert changed.json()["pending_publisher_key"] is None
        assert (await confirm(public_key, second_id)).status_code == 409
        third_id = await preview()
        assert third_id != second_id
        assert (await confirm(public_key, second_id)).status_code == 409
        assert publisher.requests == [INDEX_URL] * 3

        outcomes = await asyncio.gather(
            confirm(public_key, third_id), confirm(public_key, third_id)
        )
        assert sorted(outcome.status_code for outcome in outcomes) == [200, 409]
        status = (await client.get(URL)).json()
        assert status["pinned_publisher_key"] == public_key
        assert status["pending_publisher_key"] is None
        assert status["pending_preview_id"] is None
        assert publisher.requests == [INDEX_URL] * 4 + [EU_URL]
        assert (await client.get("/api/settings")).json()["source_boards"]["greenhouse"] == [
            "synthetic-eu"
        ]


async def test_first_confirmation_rechecks_publisher_before_importing(
    discovery_database: str,
    tmp_path: Path,
) -> None:
    app = create_app(Settings(database_url=discovery_database), data_dir=tmp_path)
    first_key = Ed25519PrivateKey.generate()
    next_key = Ed25519PrivateKey.generate()
    packs = {EU_URL: pack(first_key, "eu")}
    publisher = Transport(signed_index(first_key, packs), packs)
    app.state.pack_subscriptions = PackSubscriptions(SettingsStore(tmp_path), download=publisher)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        await client.put(URL, json=config().model_dump())
        preview = (await client.post(f"{URL}/refresh")).json()
        next_packs = {EU_URL: pack(next_key, "eu")}
        publisher.responses.update({INDEX_URL: signed_index(next_key, next_packs), **next_packs})
        rejected = await client.post(
            f"{URL}/refresh",
            json={
                "confirm_publisher_key": preview["pending_publisher_key"],
                "preview_id": preview["pending_preview_id"],
            },
        )
        assert rejected.status_code == 409
        assert "key changed" in rejected.json()["detail"]
        assert publisher.requests == [INDEX_URL, INDEX_URL]
        status = (await client.get(URL)).json()
        assert status["pinned_publisher_key"] is None
        assert status["pending_publisher_key"] is None
        assert status["pending_preview_id"] is None
        assert status["last_success_at"] is None
        assert not (await client.get("/api/settings")).json()["source_boards"]["greenhouse"]
        reloaded = (await client.post(f"{URL}/refresh")).json()
        assert reloaded["pending_publisher_key"] == next_key.public_key().public_bytes_raw().hex()
        assert reloaded["pending_preview_id"] != preview["pending_preview_id"]
