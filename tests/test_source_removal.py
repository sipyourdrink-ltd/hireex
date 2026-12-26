"""A removed employer is not fetched, stored, shown, exported or re-imported."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app import purge_removed
from app.db import session_scope, upgrade_head
from app.profile_store import ProfileStore
from app.routes.posting_fields import _load_posting
from app.services import admin
from app.services.actions import UnknownJob, record_action, record_note
from app.services.agent_data import (
    UnknownPosting,
    create_hunt,
    list_hunt_results,
    record_hunt_result,
)
from app.services.ingest import IngestRun, IngestService
from app.services.notifications import NotificationService, PreferencePatch
from app.services.pack_jobs import export_jobs, job_request
from app.services.privacy import PrivacyService
from app.services.scoring import UnknownScoreJob, score_posting
from app.settings_store import SettingsStore, UserSettings
from app.tables.identity import User
from app.tables.jobs import JobPostingRow
from domain.job_query import JobFilter, query_job_detail, query_jobs
from domain.packs.format import JobEntry, PackError
from domain.packs.sources import Selection, _valid_board, export_entries
from domain.profile import CandidateProfile
from domain.sources import FetchRequest, RawPosting, SourceFailure, build_registry
from domain.sources.removed import ENV_VAR, SHIPPED_LIST, removal_list
from test_discovery import _new_user
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database
from test_jobicy import MemoryPolicy
from test_scoring import CountingClient, _own_key_settings
from test_settings import _downgrade_to

NOW = datetime(2026, 12, 11, tzinfo=UTC)
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _raw(source: str, company: str, url: str) -> RawPosting:
    return RawPosting(
        source=source,
        source_job_id=None,
        url=url,
        title=f"Engineer at {company}",
        company=company,
        location="Remote",
        work_type="remote",
        salary_min=None,
        salary_max=None,
        salary_currency=None,
        salary_period=None,
        keywords=(),
        description=f"Synthetic description for {url}",
        attribution=f"{source} {company}",
        posted_at=None,
        collected_at=NOW,
    )


GONE = [
    _raw("greenhouse", "acme", "https://boards.greenhouse.io/acme/jobs/1"),
    _raw("remoteok", "Acme", "https://remoteok.com/remote-jobs/7"),
    _raw("airtable", "A.C.M.E.", "https://example.org/careers/2"),
    _raw("airtable", "Unnamed", "https://job-boards.greenhouse.io/acme/jobs/3"),
]
KEPT = _raw("greenhouse", "acme-labs", "https://boards.greenhouse.io/acme-labs/jobs/4")


def test_the_public_search_page_follows_the_shipped_list() -> None:
    engine = (PROJECT_ROOT / "web/public/find/engine.js").read_text(encoding="utf-8")
    listed = re.search(r"const removed = (\[[^\]]*\]);", engine)
    assert listed is not None
    shipped = json.loads(SHIPPED_LIST.read_text(encoding="utf-8"))
    assert sorted(json.loads(listed[1])) == sorted(
        row["slug"] for row in shipped if row["source"] == "greenhouse"
    )


def test_the_shipped_list_is_empty_and_the_operator_can_extend_it() -> None:
    assert json.loads(SHIPPED_LIST.read_text()) == []
    assert not removal_list({})
    listed = removal_list({ENV_VAR: "Greenhouse:Acme, lever:initech"})
    assert listed.board("greenhouse", "ACME") and listed.board("lever", "initech")
    assert not listed.board("lever", "acme")
    for posting in GONE:
        assert listed.posting(posting.source, posting.company, posting.url), posting.url
    assert not listed.posting(KEPT.source, KEPT.company, KEPT.url)
    assert not listed.posting("lever", "acme", "https://jobs.lever.co/acme/1")
    for malformed in ("acme", "greenhouse:", "greenhouse:a b/c", "greenhouse:---"):
        with pytest.raises(ValueError, match="removal entry"):
            removal_list({ENV_VAR: malformed})


async def test_a_removed_board_is_never_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VAR, "greenhouse:acme")
    seen: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text="")

    async with build_registry("https://example.invalid", transport=httpx.MockTransport(reply)) as r:
        with pytest.raises(SourceFailure, match="removed"):
            async for _ in r.stream(FetchRequest("greenhouse", slug="Acme")):
                pass
    assert seen == []
    pointer = JobEntry(
        kind="job", url="https://boards.greenhouse.io/acme/jobs/1", adapter="greenhouse",
        company="acme", title="Engineer", remote=True, first_seen="2026-12-01",
        last_seen="2026-12-11", content_hash="a" * 64,
    )
    assert job_request(pointer) is None


@pytest.mark.parametrize("entry", ["greenhouse:*", "airtable:*", "*:*", "jobicy:**", "remoteok:a*"])
def test_feed_markers_are_explicit(entry: str) -> None:
    with pytest.raises(ValueError, match="removal entry"):
        removal_list({ENV_VAR: entry})


def test_feed_exclusions_are_independent_of_employer_names() -> None:
    listed = removal_list({ENV_VAR: "JOBICY:*, remoteok:*"})
    assert listed.company_keys() == {}
    assert listed.posting("jobicy", "Acme", "https://example.org/1")
    assert listed.posting("remoteok", "Acme", "https://example.org/2")
    for url in (
        "https://jobicy.com/jobs/3-synthetic",
        "https://JOBICY.COM/api/jobs?count=2",
        "https://remoteok.com/remote-jobs/4",
        "https://remoteok.com/jobs/5",
        "https://remoteok.com/api",
        "https://remoteok.com/remote-jobs.json",
    ):
        assert listed.posting("airtable", "Another", url)
        assert listed.posting("lever", "Another", "https://example.org/3", url)
    for url in (
        "https://jobicy.com.example.org/jobs/1",
        "https://remoteok.com.evil.example/remote-jobs/1",
        "https://example.org/?next=https://remoteok.com/api",
        "https://remoteok.com/apiary",
        "https://jobicy.com/about",
    ):
        assert not listed.posting("airtable", "Acme", url)
    mixed = removal_list({ENV_VAR: "jobicy:* greenhouse:acme"})
    assert mixed.posting("remoteok", "Acme", "https://example.org/1")
    assert not mixed.posting("remoteok", "Globex", "https://remoteok.com/remote-jobs/2")
    scoped = removal_list({ENV_VAR: "jobicy:acme"})
    assert scoped.posting("jobicy", "Acme", "https://jobicy.com/jobs/1")
    assert not scoped.posting("jobicy", "Globex", "https://jobicy.com/jobs/2")


@pytest.mark.parametrize("source", ["jobicy", "remoteok"])
async def test_removed_feed_stops_before_claim_or_http(
    source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_VAR, f"{source}:*")
    policy = MemoryPolicy()
    transport = httpx.MockTransport(lambda request: pytest.fail(str(request.url)))
    async with build_registry(
        "https://example.invalid", transport=transport, sync_policy=policy,
        clock=lambda: NOW.replace(minute=1),
    ) as registry:
        request = FetchRequest(source)
        report = await registry.collect([request])
        assert not report.postings and report.requests_made == 0
        assert len(report.failures) == 1 and "removed" in report.failures[0].reason
        adapter = registry._adapters[source]
        with pytest.raises(SourceFailure, match="removed"):
            async for _ in adapter.fetch(request):
                pytest.fail("unexpected posting")
        assert registry.budget.used == 0
    assert not policy.claims


async def test_legacy_remoteok_stops_before_cache_and_robots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.sources.remote_rss import adapter
    from flows import ingest

    async def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("unexpected call")

    monkeypatch.setenv(ENV_VAR, "remoteok:*")
    monkeypatch.setattr(ingest._redis_cache, "single_flight", unexpected)
    # Restore the autouse robots stub before the fixture restores the real check.
    with monkeypatch.context() as guarded:
        guarded.setattr(adapter, "ensure_allowed", unexpected)
        collector = adapter.RemoteOKAdapter()
        assert await ingest.fetch_jobs_from_source("remoteok", "engineer", adapter=collector) == []
        assert await collector.search_jobs("engineer") == []


def test_removed_feed_job_pack_pointer_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    pointer = JobEntry(
        kind="job", url="https://remoteok.com/remote-jobs/1", adapter="remoteok",
        company="Acme", title="Engineer", remote=True, first_seen="2026-12-01",
        last_seen="2026-12-11", content_hash="a" * 64,
    )
    monkeypatch.setenv(ENV_VAR, "jobicy:*")
    assert job_request(pointer) == FetchRequest("remoteok")
    monkeypatch.setenv(ENV_VAR, "remoteok:*")
    assert job_request(pointer) is None


async def _ingest(store: SettingsStore, user: UUID, postings: list[RawPosting]) -> object:
    return await IngestService(store).ingest(user, postings, IngestRun(NOW))


async def _visible(user: UUID) -> set[str]:
    async with session_scope(user_id=user) as session:
        page = await query_jobs(session, user_id=user, filter=JobFilter(page_size=50))
    return {item.url for item in page.items}


async def _count(table: str) -> int:
    async with session_scope() as session:
        return int(await session.scalar(text(f"SELECT count(*) FROM {table}")) or 0)


async def test_ingest_skips_and_reads_hide_until_purge_deletes(
    discovery_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SettingsStore(tmp_path)
    user = await _new_user()
    await _ingest(store, user, [*GONE, KEPT])
    async with session_scope(user_id=user) as session:
        ids = {
            url: posting
            for posting, url in await session.execute(text("SELECT id, url FROM job_postings"))
        }
    assert len(ids) == 5
    async with session_scope(user_id=user) as session:
        await record_note(
            session, user_id=user, posting_id=ids[GONE[0].url], note="private note"
        )

    monkeypatch.setenv(ENV_VAR, "greenhouse:acme")
    assert await _visible(user) == {KEPT.url}
    async with session_scope(user_id=user) as session:
        detail = await query_job_detail(
            session, user_id=user, filter=JobFilter(), job_id=ids[GONE[0].url]
        )
    assert detail is None
    with pytest.raises(PackError):
        await export_jobs(user, [ids[GONE[0].url]])

    first = await purge_removed.purge(discovery_database)
    assert first["postings"] == 4
    assert first["user_job_states"] >= 1
    assert await _count("job_postings") == 1
    assert (await purge_removed.purge(discovery_database))["postings"] == 0

    outcome = await _ingest(store, user, [*GONE, KEPT])
    assert outcome.accepted == 1  # type: ignore[attr-defined]
    assert await _count("job_postings") == 1
    async with session_scope(user_id=user) as session:
        assert await session.get(JobPostingRow, ids[GONE[0].url]) is None


@pytest.mark.parametrize(
    ("feed", "link"),
    [
        ("jobicy", "https://jobicy.com/jobs/9-engineer"),
        ("remoteok", "https://remoteok.com/remote-jobs/9"),
    ],
)
async def test_feed_lite_read_import_and_purge(
    feed: str, link: str, discovery_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SettingsStore(tmp_path)
    collector, reader = await _new_user(), await _new_user()
    direct_url = "https://remoteok.com/remote-jobs/10" if feed == "remoteok" else "https://example.org/1"
    direct = _raw(feed, "Acme", direct_url)
    copy = _raw("airtable", "Another", link)
    mirror = replace(_raw("airtable", "Mirror", "https://example.org/2"), original_url=link)
    kept = _raw("airtable", "Acme", "https://example.org/3")
    jobs = [direct, copy, mirror, kept]
    assert (await IngestService(store).ingest(collector, jobs, IngestRun(NOW))).accepted == 4
    assert await _visible(reader) == {job.url for job in jobs}
    if feed == "jobicy":
        async with session_scope(user_id=collector) as session:
            await session.execute(
                text(
                    "INSERT INTO jobicy_status(posting_id, checked_at, status) "
                    "SELECT id, now(), 'active' FROM job_postings WHERE source = 'jobicy'"
                )
            )
    monkeypatch.setenv(ENV_VAR, f"{feed}:*")
    async with session_scope(user_id=reader) as session:
        await session.execute(text("SET LOCAL ROLE hireex_app"))
        assert await session.scalar(text("SELECT count(*) FROM posting_observations")) == 0
        boards = await session.scalars(text("SELECT board FROM posting_boards"))
        assert list(boards) == [f"{feed}:*"]
        page = await query_jobs(session, user_id=reader, filter=JobFilter())
        assert {job.url for job in page.items} == {kept.url}
    assert await _visible(reader) == {kept.url}
    result = await IngestService(store).ingest(reader, jobs, IngestRun(NOW))
    assert result.accepted == 1
    first = await purge_removed.purge(discovery_database)
    assert first["postings"] == 3
    assert first["jobicy_status"] == (1 if feed == "jobicy" else 0)
    again = await purge_removed.purge(discovery_database)
    assert again["postings"] == again["jobicy_status"] == 0
    assert await _count("job_postings") == 1
    assert await _visible(reader) == {kept.url}


def test_board_packs_neither_export_nor_import_a_removed_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV_VAR, "greenhouse:acme")
    settings = UserSettings.model_validate(
        {"sources": {"greenhouse": True}, "source_boards": {"greenhouse": ["Acme", "other"]}}
    )
    assert export_entries(settings, Selection()) == [
        {"kind": "source", "adapter": "greenhouse", "slug": "other"}
    ]
    assert not _valid_board("greenhouse", "acme")


async def test_the_older_runtime_neither_requests_nor_ingests_a_removed_employer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.sources.ats_direct import adapter as ats
    from flows import ingest

    async def slugs(_key: str) -> list[str]:
        return ["acme", "globex"]

    async def no_wait() -> None:
        return None

    async def cached(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [
            {"company_title": "Acme", "job_posting_url": "https://remoteok.com/remote-jobs/1"},
            {"company_title": "Globex", "job_posting_url": "https://remoteok.com/remote-jobs/2"},
            {
                "company_title": "Beta",
                "job_posting_url": "https://remoteok.com/remote-jobs/3",
                "raw_payload": {"apply_url": "https://boards.greenhouse.io/acme/jobs/9"},
            },
        ]

    requested: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, json={"jobs": []})

    monkeypatch.setenv("HIREEX_REMOVED_BOARDS", "greenhouse:acme")
    monkeypatch.setattr(ats, "load_companies_with_seed", slugs)
    monkeypatch.setattr(ats, "_polite_sleep", no_wait)
    adapter = ats.GreenhouseAdapter()
    await adapter.initialize()
    await adapter.teardown()
    adapter._client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    await adapter.search_jobs("engineer")
    await adapter.teardown()
    assert "/v1/boards/globex/jobs" in requested
    assert not any("acme" in path for path in requested)

    monkeypatch.setattr(ingest._redis_cache, "single_flight", cached)
    rows = await ingest.fetch_jobs_from_source("remoteok", "engineer", adapter=object())
    assert [row["company_title"] for row in rows] == ["Globex"]


async def test_legacy_verifier_skips_removed_feeds_and_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flows import verify_jobs as flow

    monkeypatch.setenv(ENV_VAR, "remoteok:* greenhouse:acme")
    seen: list[str] = []

    async def candidates(_batch: int, sources: list[str]) -> list[dict[str, Any]]:
        assert sources == ["greenhouse"]
        return [
            {
                "id": 1,
                "source": "greenhouse",
                "job_posting_url": "https://boards.greenhouse.io/other/jobs/1",
            }
        ]

    def reply(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\\nAllow: /")
        return httpx.Response(302, headers={"Location": "https://remoteok.com/jobs/1"})

    monkeypatch.setattr(flow, "_load_candidates", candidates)
    transport = httpx.MockTransport(reply)
    assert (await flow.verify_jobs(sources=["remoteok"], transport=transport))["checked"] == 0
    assert not seen
    report = await flow.verify_jobs(sources=["remoteok", "greenhouse"], transport=transport)
    assert report["skipped_removed"] == 1
    assert report["errors"] == report["verified"] == 0
    assert seen[-1].endswith("/other/jobs/1")
    assert all("remoteok" not in url for url in seen)


async def test_no_reader_hands_out_a_removed_posting_or_a_copy_of_it(
    discovery_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy sits on another board and names the removed board as its original."""

    copy = replace(
        _raw("jobicy", "Beta Robotics", "https://jobicy.com/jobs/9-engineer"),
        original_url="https://boards.greenhouse.io/acme/jobs/9",
    )
    store = SettingsStore(tmp_path)
    user = await _new_user()
    await _ingest(store, user, [GONE[0], copy, KEPT])
    notices = NotificationService("synthetic-notice-secret")
    await notices.update_preferences(
        user, PreferencePatch(topics={"good_match": {"in_app": True, "email": False}})
    )
    async with session_scope(user_id=user) as session:
        ids = {
            url: posting
            for posting, url in await session.execute(text("SELECT id, url FROM job_postings"))
        }
        hunt = await create_hunt(session, user, now=NOW)
        for identifier in ids.values():
            await record_hunt_result(session, user, run_id=hunt.run_id, posting_id=identifier)
            await record_action(session, user_id=user, posting_id=identifier, action="saved")
    for raw in (GONE[0], copy, KEPT):
        await notices.record_good_match(
            user, posting_id=ids[raw.url], title=raw.title, company=raw.company,
            score=90, threshold=80, link=raw.url,
        )
    assert await notices.unread_count(user) == 3

    monkeypatch.setenv(ENV_VAR, "greenhouse:acme")
    assert await _visible(user) == {KEPT.url}
    async with session_scope(user_id=user) as session:
        actor = await session.get(User, user)
    assert actor is not None
    assert [job.company for job in (await admin.list_jobs(actor)).items] == [KEPT.company]

    page = await notices.list_notifications(user)
    assert [item.link for item in page.items] == [KEPT.url]
    assert page.unread == await notices.unread_count(user) == 1

    settings = _own_key_settings(tmp_path / "keys", user)
    model = CountingClient()
    for raw in (GONE[0], copy):
        posting = ids[raw.url]
        with pytest.raises(HTTPException):
            await _load_posting(actor, posting)
        async with session_scope(user_id=user) as session:
            assert [row.url for row in (await list_hunt_results(session, user)).items] == [KEPT.url]
            detail = await query_job_detail(
                session, user_id=user, filter=JobFilter(), job_id=posting
            )
            assert detail is None
            with pytest.raises(UnknownPosting):
                await record_hunt_result(session, user, run_id=hunt.run_id, posting_id=posting)
            with pytest.raises(UnknownJob):
                await record_action(session, user_id=user, posting_id=posting, action="applied")
            with pytest.raises(UnknownScoreJob):
                await score_posting(
                    session, user_id=user, posting_id=posting, profile=CandidateProfile(),
                    profile_version=1, settings=settings, client=model,
                )
    assert model.calls == 0

    export = await PrivacyService(tmp_path, store, ProfileStore(tmp_path)).export(user)
    shown = json.dumps(export)
    assert GONE[0].url not in shown and copy.url not in shown and "/acme/jobs/9" not in shown
    assert KEPT.url in shown
    # The person's own record still says which job it was.
    saved = {row["posting"]["company"]: row for row in export["job_actions"]["states"]}
    assert saved["acme"]["action"] == "saved"
    assert saved["acme"]["posting"]["withheld"] == "removed at the employer's request"

    assert (await purge_removed.purge(discovery_database))["postings"] == 2
    async with session_scope(user_id=user) as session:
        left = set(await session.scalars(text("SELECT url FROM job_postings")))
    assert left == {KEPT.url}


async def test_mirror_board_survives_collector_erasure(
    discovery_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SettingsStore(tmp_path)
    collector, reader = await _new_user(), await _new_user()
    mirror = replace(
        _raw("jobicy", "Beta Robotics", "https://jobicy.com/jobs/9-engineer"),
        original_url="https://boards.greenhouse.io/Acme/jobs/9",
    )
    await _ingest(store, collector, [mirror, KEPT])
    assert await _visible(reader) == {mirror.url, KEPT.url}
    async with session_scope(user_id=reader) as session:
        await session.execute(text("SET LOCAL ROLE hireex_app"))
        assert await session.scalar(text("SELECT count(*) FROM posting_observations")) == 0
        assert list(await session.scalars(text("SELECT board FROM posting_boards"))) == [
            "greenhouse:acme"
        ]
    monkeypatch.setenv(ENV_VAR, "greenhouse:acme")
    async with session_scope(user_id=reader) as session:
        await session.execute(text("SET LOCAL ROLE hireex_app"))
        shown = await query_jobs(session, user_id=reader, filter=JobFilter())
        assert {item.url for item in shown.items} == {KEPT.url}
    async with session_scope(user_id=collector) as session:
        outcome = await session.scalar(text("SELECT public.hireex_erase_account()"))
        assert outcome["deleted"]["posting_observations"] > 0
    assert await _visible(reader) == {KEPT.url}
    counts = await purge_removed.purge(discovery_database)
    assert counts["postings"] == counts["posting_boards"] == 1
    assert await _visible(reader) == {KEPT.url}


async def test_upgrading_backfills_only_public_board_keys(
    discovery_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _new_user()
    mirror = replace(
        _raw("remoteok", "Beta Robotics", "https://remoteok.com/remote-jobs/9"),
        original_url="https://jobs.eu.lever.co/Acme/9",
    )
    await _ingest(SettingsStore(tmp_path), user, [mirror, KEPT])
    await asyncio.to_thread(_downgrade_to, discovery_database, "0025_sources_closures")
    await upgrade_head(discovery_database)
    async with session_scope(user_id=user) as session:
        assert await session.scalar(text(
            "SELECT relforcerowsecurity FROM pg_class WHERE oid = 'posting_observations'::regclass"
        ))
        keys = set(await session.scalars(text("SELECT board FROM posting_boards")))
        assert "lever:acme" in keys
        assert keys <= {"lever:acme", "greenhouse:acme-labs"}
    monkeypatch.setenv(ENV_VAR, "lever:acme")
    assert await _visible(await _new_user()) == {KEPT.url}
