"""Subscription lifecycle against disposable PostgreSQL and synthetic publishers."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import close_database, configure_database, session_scope
from app.main import create_app
from app.pack_subscription import PackSubscription, PackSubscriptionConfig
from app.services.actions import get_history, get_state, record_action, record_note
from app.services.discovery import source_requests
from app.services.ingest import IngestRun, _normalize
from app.services.pack_downloads import PackUnavailable
from app.services.pack_jobs import JobImportCounts, fetch_job_postings
from app.services.pack_subscriptions import PackSubscriptions
from app.settings_store import SettingsPatch, SettingsStore, UserSettings
from app.tables.discovery import RunPostingRow, start_run
from app.tables.jobs import UPSERT_SQL, _posting_values
from domain.jobs import dedup_key, identity_text
from domain.packs.format import JobEntry
from domain.sources import RawPosting
from test_discovery import _new_user
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database
from test_pack_index import EU_URL, INDEX_URL, NA_URL, Transport, pack, signed_index
from test_pack_jobs import Origin, _pointer, _postings
from test_sources import FakeClock, FakeWeb, make_registry

pytestmark = pytest.mark.usefixtures("reopened_sources")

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
    await store.update(user, SettingsPatch(sources={"greenhouse": True}))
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


class BoardSettingsMemory:
    """Run the subscription transaction callback without a database or any jobs."""

    def __init__(self, user: UUID, initial: UserSettings) -> None:
        self.user, self.settings = user, initial

    async def get(self, user: UUID) -> UserSettings:
        assert user == self.user
        return self.settings

    async def mutate(
        self, user: UUID, change: Callable[[UserSettings], UserSettings], *, skip_unchanged: bool
    ) -> UserSettings:
        assert user == self.user and skip_unchanged
        self.settings = change(self.settings)
        return self.settings

    async def mutate_in_transaction(
        self,
        user: UUID,
        change: Callable[[None, UserSettings], Awaitable[UserSettings]],
        *,
        skip_unchanged: bool,
    ) -> UserSettings:
        assert user == self.user and skip_unchanged
        self.settings = await change(None, self.settings)
        return self.settings


@pytest.mark.parametrize("later_refresh", [False, True], ids=["confirmation", "scheduled"])
async def test_board_import_preserves_a_disabled_provider_and_retained_boards(
    later_refresh: bool,
) -> None:
    user = uuid4()
    key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    now = NOW
    retained, added = "Fictional-X173", "fictional-x173"
    store = BoardSettingsMemory(
        user,
        UserSettings.model_validate(
            {
                "sources": {"greenhouse": False},
                "source_boards": {"greenhouse": [retained]},
            }
        ),
    )

    def snapshot(*slugs: str) -> dict[str, bytes]:
        packs = {
            EU_URL: pack(
                key,
                "eu",
                [{"kind": "source", "adapter": "greenhouse", "slug": slug} for slug in slugs],
            )
        }
        return {INDEX_URL: signed_index(key, packs), **packs}

    origin = Transport(signed_index(key, {}), {})
    origin.responses = snapshot(retained) if later_refresh else snapshot(retained, added, added)
    service = PackSubscriptions(store, download=origin, clock=lambda: now)
    await service.configure(user, config(interval=4))
    now += timedelta(hours=4)
    await service.refresh(user, scheduled=True)
    assert origin.requests == []
    preview = await service.refresh(user)
    assert preview is not None and preview.pending_preview_id is not None
    assert origin.requests == [INDEX_URL]
    before = await store.get(user)
    assert before.source_boards.greenhouse == [retained]
    assert not before.sources.greenhouse

    subscription = await service.refresh(
        user,
        confirm_publisher_key=preview.pending_publisher_key,
        preview_id=preview.pending_preview_id,
    )
    assert subscription is not None and subscription.pinned_publisher_key is not None
    if later_refresh:
        assert (await store.get(user)).source_boards.greenhouse == [retained]
        assert not (await store.get(user)).sources.greenhouse
        origin.responses = snapshot(retained, added, added)
        now += timedelta(hours=4)
        subscription = await service.refresh(user, scheduled=True)
        assert subscription is not None and subscription.last_success_at == now
    assert subscription.managed_boards == {"greenhouse": [added]}
    settings = await store.get(user)
    assert settings.source_boards.greenhouse == [retained, added]
    assert not settings.sources.greenhouse
    assert subscription.managed_source_flags == []
    await service.remove(user, keep_imported=False)
    assert (await store.get(user)).source_boards.greenhouse == [retained]
    assert not (await store.get(user)).sources.greenhouse


async def test_unsupported_board_region_stops_confirmation_and_scheduled_update() -> None:
    user = uuid4()
    key = Ed25519PrivateKey.generate()
    now = NOW
    store = BoardSettingsMemory(user, UserSettings.model_validate({"sources": {"lever": True}}))
    board = {"kind": "source", "adapter": "lever", "slug": "Synthetic-Case"}
    unsupported = {EU_URL: pack(key, "eu", [board | {"region": "eu"}, _pointer().model_dump()])}
    origin = Transport(signed_index(key, unsupported), unsupported)

    async def read_jobs(entries: list[JobEntry]):
        assert not entries
        return await fetch_job_postings(entries)

    service = PackSubscriptions(store, download=origin, read_jobs=read_jobs, clock=lambda: now)
    await service.configure(user, config(interval=4))
    rejected = await import_first_pack(service, user)
    assert "Unsupported board hosting region" in (rejected.last_error or "")
    assert rejected.pinned_publisher_key is rejected.pending_publisher_key is None
    assert rejected.last_success_at is None and not rejected.managed_boards
    assert not source_requests(store.settings)[0]

    # The list's scope does not select a hosting instance.
    supported = {EU_URL: pack(key, "eu", [board | {"region": "global", "slug": "Saved-Case"}])}
    origin.responses = {INDEX_URL: signed_index(key, supported), **supported}
    accepted = await import_first_pack(service, user)
    assert accepted.managed_boards == {"lever": ["Saved-Case"]}
    assert accepted.pinned_publisher_key and accepted.last_success_at == now

    origin.responses = {INDEX_URL: signed_index(key, unsupported), **unsupported}
    now += timedelta(hours=4)
    paused = await service.refresh(user, scheduled=True)
    assert paused and paused.paused
    assert "Unsupported board hosting region" in (paused.last_error or "")
    assert paused.pinned_publisher_key == accepted.pinned_publisher_key
    assert paused.last_success_at == accepted.last_success_at
    assert paused.managed_boards == accepted.managed_boards
    requests, failures = source_requests(store.settings)
    assert not failures and [(req.slug, req.region) for req in requests] == [("Saved-Case", None)]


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
    await store.update(user, SettingsPatch(sources={"greenhouse": True}))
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
    assert (await store.get(user)).sources.greenhouse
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


def _ashby_entries() -> list[JobEntry]:
    return [
        _pointer().model_copy(
            update={"adapter": "ashby", "url": f"https://jobs.ashbyhq.com/Synthetic-Labs/{role}"}
        )
        for role in ("B", "A")
    ]


async def _ashby_jobs(entries: list[JobEntry]) -> tuple[list[RawPosting], JobImportCounts]:
    web = FakeWeb()
    web.route("https://api.ashbyhq.com/robots.txt", "User-agent: *\nAllow: /\n")
    web.route(
        "https://api.ashbyhq.com/posting-api/job-board/Synthetic-Labs?includeCompensation=true",
        {
            "jobs": [
                {
                    "isListed": True,
                    "title": "Synthetic Engineer",
                    "jobUrl": entry.url,
                    "location": "Synthetic City",
                    "workplaceType": "Remote",
                    "descriptionPlain": f"Operate synthetic services for team {entry.url[-1]}.",
                }
                for entry in _ashby_entries()
            ]
        },
    )
    return await fetch_job_postings(
        entries, registry_factory=lambda: make_registry(web, FakeClock())
    )


async def test_ashby_identity_without_id_tracks_the_job_link() -> None:
    entries = _ashby_entries()
    (b, a), counts = await _ashby_jobs(entries)
    assert counts.failed_jobs == 0 and [b.url, a.url] == [entry.url for entry in entries]
    assert a.source_job_id is b.source_job_id is None

    def key(raw: RawPosting) -> str:
        return dedup_key(_normalize(raw, IngestRun(NOW)))

    assert key(a) != key(b)
    assert key(a) == key(replace(a, title="New title", location=None, url=a.url + "?utm_source=x"))
    assert key(a) != key(replace(a, company=a.company.lower()))
    assert key(a) != key(replace(a, url=a.url.lower()))
    for parameter in ("jobId", "opaque"):
        assert key(replace(a, url=f"{a.url}?{parameter}=1")) != key(
            replace(a, url=f"{a.url}?{parameter}=2")
        )
    assert key(replace(a, source_job_id="123")) == key(replace(b, source_job_id="123"))


async def _legacy_ashby(session: AsyncSession, raw: RawPosting) -> tuple[UUID, str]:
    # Reproduce the shipped fallback independently of the current dedup_key.
    posting = _normalize(raw, IngestRun(raw.collected_at))
    parts = (posting.source, posting.company, posting.title, posting.location, posting.work_type)
    old_key = sha256("\x1f".join(map(identity_text, parts)).encode()).hexdigest()
    values = _posting_values(posting) | {"dedup_key": old_key}
    return (await session.execute(UPSERT_SQL, values)).scalar_one(), old_key


def _ashby_pack() -> Transport:
    key = Ed25519PrivateKey.generate()
    packs = {EU_URL: pack(key, "eu", [entry.model_dump() for entry in _ashby_entries()])}
    return Transport(signed_index(key, packs), packs)


async def test_ashby_concurrent_replay_preserves_saved_job_and_ownership(
    discovery_database: str, tmp_path: Path
) -> None:
    owner, other = await _new_user(), await _new_user()
    await close_database()
    configure_database(discovery_database, runtime_role="hireex_app")
    (b, a), _ = await _ashby_jobs(_ashby_entries())
    old = replace(
        a,
        description="Original synthetic team A.",
        collected_at=a.collected_at - timedelta(days=1),
        attribution="Original synthetic feed",
    )
    async with session_scope(user_id=owner) as session:
        a_id, a_key = await _legacy_ashby(session, old)
        run = await start_run(session, owner, now=old.collected_at)
        session.add(
            RunPostingRow(
                user_id=owner, run_id=run.id, posting_id=a_id, observed_at=old.collected_at
            )
        )
        await record_action(session, user_id=owner, posting_id=a_id, action="saved")
        await record_note(session, user_id=owner, posting_id=a_id, note="Team A only")
        history = await get_history(session, user_id=owner, posting_id=a_id)
        assert len(history.events) == 2

    # Race the first import of B, then replay in opposing orders. No sleeps.
    ready = asyncio.Barrier(2)

    async def read_jobs(entries: list[JobEntry]) -> tuple[list[RawPosting], JobImportCounts]:
        rows, counts = await _ashby_jobs(entries)
        if await ready.wait():
            rows.reverse()
        return rows, counts

    service = PackSubscriptions(
        SettingsStore(tmp_path), download=_ashby_pack(), read_jobs=read_jobs, clock=lambda: NOW
    )
    users = (owner, other)
    for user in users:
        await service.store.update(user, SettingsPatch(sources={"ashby": True}))
        await service.configure(user, config())
    async with asyncio.timeout(20):
        first = await asyncio.gather(*(import_first_pack(service, user) for user in users))
        again = await asyncio.gather(*(service.refresh(user) for user in users))
    assert first == again
    assert all(result.last_error is None and result.last_success_at == NOW for result in first)
    rows = await _postings(owner)
    assert len(rows) == 2
    by_url = {row.url: row for row in rows}
    saved, new = by_url[a.url], by_url[b.url]
    assert (saved.id, saved.dedup_key, saved.first_seen_at) == (a_id, a_key, old.collected_at)
    assert saved.attribution == old.attribution and saved.description == a.description
    assert new.id != a_id and new.first_seen_at == b.collected_at
    assert new.description == b.description
    assert saved.last_seen_at == new.last_seen_at == NOW
    assert saved.source_job_id is new.source_job_id is None
    assert [job for result in first for job in result.managed_job_ids] == [new.id]
    for user, result in zip(users, first, strict=True):
        await service.remove(user, keep_imported=False)
        async with session_scope(user_id=user) as session:
            state = await get_state(session, user_id=user, posting_id=a_id)
            events = await get_history(session, user_id=user, posting_id=a_id)
            memberships = (
                await session.execute(
                    select(
                        RunPostingRow.run_id, RunPostingRow.posting_id, RunPostingRow.observed_at
                    )
                )
            ).all()
            assert not state.archived
            if user == owner:
                assert state.action == "saved" and state.note == "Team A only"
                assert events == history
                assert memberships == [(run.id, a_id, old.collected_at)]
            else:
                assert state.action == "open" and state.note is None
                assert not events.events and not memberships
            b_state = await get_state(session, user_id=user, posting_id=new.id)
            assert b_state.archived == bool(result.managed_job_ids)
            assert b_state.action == "open" and b_state.note is None
            observations = await session.execute(
                text("""
                    SELECT DISTINCT posting_id, canonical_url, observation->>'source'
                    FROM posting_observations
                """)
            )
            assert set(observations) == {(a_id, a.url, a.url), (new.id, b.url, b.url)}


async def test_ashby_ambiguous_history_is_held_without_dropping_other_jobs(
    discovery_database: str, tmp_path: Path
) -> None:
    user = await _new_user()
    (b, a), _ = await _ashby_jobs(_ashby_entries())
    old = replace(a, collected_at=a.collected_at - timedelta(days=1))
    async with session_scope(user_id=user) as session:
        one, _ = await _legacy_ashby(session, old)
        two, _ = await _legacy_ashby(
            session, replace(old, title="Previous title", url=old.url + "?utm_campaign=past")
        )
        assert one != two
    service = PackSubscriptions(
        SettingsStore(tmp_path), download=_ashby_pack(), read_jobs=_ashby_jobs, clock=lambda: NOW
    )
    await service.store.update(user, SettingsPatch(sources={"ashby": True}))
    await service.configure(user, config())
    result = await import_first_pack(service, user)
    assert result.last_error == "Some job postings could not be verified."
    rows = await _postings(user)
    assert len(rows) == 3
    assert {r.id for r in rows if r.last_seen_at == old.collected_at} == {one, two}
    new = next(r for r in rows if r.url == b.url)
    assert result.managed_job_ids == [new.id]
    async with session_scope(user_id=user) as session:
        observed = await session.scalars(
            text("SELECT DISTINCT posting_id FROM posting_observations")
        )
        assert list(observed) == [new.id]
