from __future__ import annotations

import csv
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.routes.agent_data import router as agent_data_router
from app.services.agent_data import (
    HUNT_SESSION_LIMITS,
    HUNT_TICK_LIMITS,
    PROBE_KINDS,
    PROBE_TTL,
    InvalidCursor,
    UnknownPosting,
    consume_signal,
    create_hunt,
    fire_query,
    hunt_results_csv,
    list_companies,
    list_signals,
    observe_signals,
    plan_queries,
    queries_csv,
    record_hunt_result,
    resolve_probe,
    signals_csv,
    unwatch_company,
    watch_company,
)
from app.tables.identity import User
from app.tables.jobs import upsert_posting
from domain.jobs import normalize_posting
from domain.sources.signals import (
    HN_ENDPOINT,
    HN_ITEM,
    HN_JOB_TAG,
    HN_THREAD_AUTHOR,
    HackerNewsSignalAdapter,
    RawSignal,
    SignalFetchRequest,
    build_signal_registry,
    classify_signal,
    resolve_company,
)
from test_identity_db import _app_role_session
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import jobs_database as jobs_database

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)


def _signal(
    url: str,
    *,
    mentions: tuple[str, ...] = ("Acme Synthetic",),
    channel: str = "hn",
    observed_at: datetime = NOW,
    text_value: str = "Acme Synthetic raised a synthetic round and is hiring.",
) -> RawSignal:
    return RawSignal(
        channel=channel,
        source_url=url,
        source_text=text_value,
        mentions=mentions,
        strength=0.5,
        observed_at=observed_at,
        metadata={"synthetic": True},
    )


def _posting_payload() -> dict[str, Any]:
    return {
        "source": "greenhouse",
        "source_job_id": "agent-1",
        "url": "https://boards.example.test/acme/jobs/agent-1",
        "title": "Backend Engineer",
        "company": "Acme Synthetic",
        "location": "Remote",
        "work_type": "remote",
        "salary_min": 100000,
        "salary_max": 140000,
        "salary_currency": "USD",
        "salary_period": "year",
        "keywords": ["Python"],
        "description": "Synthetic posting used only for hunt-result grounding.",
        "attribution": "Synthetic greenhouse feed",
        "posted_at": NOW,
        "collected_at": NOW,
        "first_seen_at": NOW,
        "last_seen_at": NOW,
    }


async def _create_user() -> UUID:
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


async def _posting_id() -> UUID:
    async with session_scope() as session:
        row = await upsert_posting(session, normalize_posting(_posting_payload()))
        return row.id


class _Classifier:
    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls = 0

    async def classify(self, signal: RawSignal, candidates: Any) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class _Search:
    def __init__(self, posting_ids: list[UUID | None]) -> None:
        self.posting_ids = posting_ids
        self.calls: list[str] = []

    async def search(self, query: str, *, limit: int) -> list[Any]:
        self.calls.append(query)
        return [{"url": f"https://search.example.test/{index}", "posting_id": posting}
                for index, posting in enumerate(self.posting_ids[:limit])]


class _Model:
    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls = 0

    async def answer(self, *, kind: str, payload: dict[str, Any]) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


async def test_deterministic_resolution_never_promotes_ambiguity_or_error() -> None:
    watched = ["Acme Synthetic", "Globex Synthetic"]
    assert resolve_company(["acme synthetic"], watched).kind == "resolved"
    ambiguous = resolve_company(["Acme Synthetic", "Globex Synthetic"], watched)
    assert ambiguous.kind == "ambiguous"

    promoted = await classify_signal(
        _signal("https://news.example.test/1", mentions=("Acme Synthetic", "Globex Synthetic")),
        watched,
        classifier=_Classifier({"kind": "resolved", "company": "Globex Synthetic"}),
    )
    assert promoted.resolution == "ambiguous"
    assert promoted.company is None

    errored = await classify_signal(
        _signal("https://news.example.test/2", mentions=("Unknown Org",)),
        watched,
        classifier=_Classifier(error=RuntimeError("provider failed")),
    )
    assert errored.resolution == "unresolved"
    assert errored.classification == "error"
    assert errored.company is None

    resolved = await classify_signal(
        _signal("https://news.example.test/3", mentions=("Unknown Org",)),
        watched,
        classifier=_Classifier({"kind": "resolved", "company": "Globex Synthetic"}),
    )
    assert resolved.resolution == "resolved"
    assert resolved.classification == "model"

    unknown = await classify_signal(
        _signal("https://news.example.test/4", mentions=("Unknown Org",)),
        watched,
        classifier=_Classifier({"kind": "resolved", "company": "Not Watched"}),
    )
    assert unknown.resolution == "unresolved"


async def test_signal_append_only_consumption_and_deduplication(jobs_database: str) -> None:
    user_id = await _create_user()
    async with _app_role_session(jobs_database, user_id) as session:
        company = await watch_company(session, user_id, "Acme Synthetic", now=NOW)

    async with _app_role_session(jobs_database, user_id) as session:
        observed = await observe_signals(
            session,
            user_id,
            [_signal("https://news.example.test/hn-1")],
            watched=[company.name],
            now=NOW,
        )
        assert observed.inserted == 1
        signal_id = observed.signals[0].id
        assert observed.signals[0].company_id == company.id
        assert observed.signals[0].resolution == "resolved"

        again = await observe_signals(
            session,
            user_id,
            [_signal("https://news.example.test/hn-1")],
            watched=[company.name],
            now=NOW,
        )
        assert again.inserted == 0
        assert again.duplicates == 1

        first = await consume_signal(session, user_id, signal_id, now=NOW)
        assert first.already_consumed is False
        second = await consume_signal(
            session, user_id, signal_id, now=NOW + timedelta(hours=1)
        )
        assert second.already_consumed is True
        assert second.consumed_at == first.consumed_at

    with pytest.raises(DBAPIError):
        async with _app_role_session(jobs_database, user_id) as session:
            await session.execute(
                text("UPDATE agent_signals SET source_text = 'rewritten'")
            )
    with pytest.raises(DBAPIError):
        async with _app_role_session(jobs_database, user_id) as session:
            await session.execute(text("DELETE FROM agent_signals"))


async def test_query_insert_before_fire_and_yield_decay(jobs_database: str) -> None:
    user_id = await _create_user()
    posting_id = await _posting_id()

    with pytest.raises(ValueError):
        async with _app_role_session(jobs_database, user_id) as session:
            await plan_queries(
                session,
                user_id,
                [{"text": "acme backend", "intent": "free_form", "channel": "web_search"}],
                now=NOW,
            )

    async with _app_role_session(jobs_database, user_id) as session:
        planned = await plan_queries(
            session,
            user_id,
            [
                {"text": "acme backend", "intent": "seed", "channel": "web_search"},
                {"text": "acme board", "intent": "recovery", "channel": "board"},
            ],
            now=NOW,
        )
        assert [query.intent for query in planned] == ["seed", "recovery"]
        assert all(query.fired_at is None for query in planned)

        untouched = await fire_query(session, user_id, planned[0].id, search=None, now=NOW)
        assert untouched.status == "not_configured"
        assert untouched.fired is False

        unsupported = await fire_query(session, user_id, planned[1].id, now=NOW)
        assert unsupported.status == "unsupported_channel"
        assert unsupported.fired is False

        search = _Search([posting_id, None])
        fired = await fire_query(
            session, user_id, planned[0].id, search=search, now=NOW
        )
        assert fired.status == "fired"
        assert fired.fired is True
        assert fired.yield_count == 1
        assert fired.cost_decay == 1.0
        assert search.calls == ["acme backend"]

        again = await fire_query(session, user_id, planned[0].id, now=NOW)
        assert again.status == "already_fired"

    async with _app_role_session(jobs_database, user_id) as session:
        extra = await plan_queries(
            session,
            user_id,
            [{"text": "acme empty", "intent": "expansion_probe", "channel": "web_search"}],
            now=NOW,
        )
        empty = await fire_query(
            session, user_id, extra[0].id, search=_Search([]), now=NOW
        )
        assert empty.yield_count == 0
        assert empty.cost_decay < 1.0


async def test_probe_cache_three_kinds_and_thirty_day_expiry(jobs_database: str) -> None:
    user_id = await _create_user()
    assert PROBE_KINDS == ("classify_signal", "relevance_gate", "boot_decomposition")

    async with _app_role_session(jobs_database, user_id) as session:
        with pytest.raises(ValueError):
            await resolve_probe(session, user_id, kind="unknown", payload={}, now=NOW)

        none = await resolve_probe(
            session, user_id, kind="relevance_gate", payload={"id": 1}, model=None, now=NOW
        )
        assert none.status == "not_configured"
        assert none.probe is None
        count = await session.scalar(text("SELECT count(*) FROM agent_probes"))
        assert count == 0

        model = _Model({"answer": True, "model": "synthetic", "tokens": 12})
        first = await resolve_probe(
            session, user_id, kind="classify_signal", payload={"id": 2}, model=model, now=NOW
        )
        assert first.status == "answered"
        assert first.cached is False
        assert first.probe is not None
        assert first.probe.expires_at - first.probe.created_at == PROBE_TTL

        second = await resolve_probe(
            session, user_id, kind="classify_signal", payload={"id": 2}, model=model, now=NOW
        )
        assert second.cached is True
        assert model.calls == 1

        later = NOW + PROBE_TTL + timedelta(seconds=1)
        third = await resolve_probe(
            session, user_id, kind="classify_signal", payload={"id": 2}, model=model, now=later
        )
        assert third.cached is False
        assert model.calls == 2

        fallback = _Model(
            {"answer": True, "model": "deterministic", "deterministic": True}
        )
        result = await resolve_probe(
            session, user_id, kind="boot_decomposition", payload={"id": 3}, model=fallback, now=NOW
        )
        assert result.status == "fallback"
        assert result.probe is None

        broken = _Model(error=RuntimeError("provider failed"))
        failure = await resolve_probe(
            session, user_id, kind="boot_decomposition", payload={"id": 4}, model=broken, now=NOW
        )
        assert failure.status == "error"
        assert failure.probe is None


async def test_hunt_results_ground_to_existing_postings(jobs_database: str) -> None:
    user_id = await _create_user()
    posting_id = await _posting_id()
    assert HUNT_TICK_LIMITS.max_wall_seconds == 120
    assert HUNT_SESSION_LIMITS.max_network_calls == 5000

    async with _app_role_session(jobs_database, user_id) as session:
        hunt = await create_hunt(session, user_id, now=NOW)
        result = await record_hunt_result(
            session, user_id, run_id=hunt.run_id, posting_id=posting_id, now=NOW
        )
        assert result.posting_id == posting_id
        assert result.source == "greenhouse"
        assert result.url.endswith("/jobs/agent-1")

        with pytest.raises(UnknownPosting):
            await record_hunt_result(
                session, user_id, run_id=hunt.run_id, posting_id=uuid4(), now=NOW
            )
        with pytest.raises(ValueError):
            await record_hunt_result(
                session,
                user_id,
                run_id=hunt.run_id,
                posting_id=posting_id,
                source="lever",
                now=NOW,
            )


async def test_cursor_pagination_has_no_duplicates_and_csv_matches_filters(
    jobs_database: str,
) -> None:
    user_id = await _create_user()
    async with _app_role_session(jobs_database, user_id) as session:
        await watch_company(session, user_id, "Acme Synthetic", now=NOW)
        signals = [
            _signal(
                f"https://news.example.test/{index}",
                channel="hn" if index % 2 == 0 else "funding_rss",
                observed_at=NOW + timedelta(minutes=index),
            )
            for index in range(7)
        ]
        await observe_signals(
            session, user_id, signals, watched=["Acme Synthetic"], now=NOW
        )

        seen: list[UUID] = []
        cursor = None
        while True:
            page = await list_signals(session, user_id, cursor=cursor, limit=3)
            seen.extend(item.id for item in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert len(seen) == len(set(seen)) == 7

        with pytest.raises(InvalidCursor):
            await list_signals(session, user_id, cursor="not-a-cursor")

        hn_page = await list_signals(session, user_id, channel="hn", limit=10)
        assert [item.channel for item in hn_page.items] == ["hn"] * 4
        assert hn_page.facets.channels["hn"] == 4
        assert hn_page.facets.resolutions["resolved"] == 4

        exported, truncated = await signals_csv(session, user_id, channel="hn")
        assert truncated is False
        rows = list(csv.DictReader(io.StringIO(exported)))
        assert len(rows) == 4
        assert {row["channel"] for row in rows} == {"hn"}

        query_page = await plan_queries(
            session,
            user_id,
            [{"text": "acme", "intent": "seed", "channel": "web_search"}],
            now=NOW,
        )
        query_csv, _ = await queries_csv(session, user_id)
        assert str(query_page[0].id) in query_csv

    async with _app_role_session(jobs_database, user_id) as session:
        hunt = await create_hunt(session, user_id, now=NOW)
        await record_hunt_result(
            session, user_id, run_id=hunt.run_id, posting_id=await _posting_id(), now=NOW
        )
        hunt_csv, _ = await hunt_results_csv(session, user_id, run_id=hunt.run_id)
        assert hunt_csv.splitlines()[0] == (
            "id,run_id,query_id,posting_id,source,attribution,url,created_at"
        )
        assert "greenhouse" in hunt_csv


async def test_tenant_isolation_and_no_company_to_board_guessing(jobs_database: str) -> None:
    owner_id = await _create_user()
    other_id = await _create_user()
    async with _app_role_session(jobs_database, owner_id) as session:
        company = await watch_company(session, owner_id, "Acme Synthetic", now=NOW)
        assert company.slug is None and company.source is None
        with pytest.raises(ValueError):
            await watch_company(
                session, owner_id, "Acme Synthetic 2", source="greenhouse", now=NOW
            )
        await observe_signals(
            session, owner_id, [_signal("https://news.example.test/owner")],
            watched=["Acme Synthetic"], now=NOW,
        )

    async with _app_role_session(jobs_database, other_id) as session:
        assert await list_companies(session, other_id) == []
        page = await list_signals(session, other_id, limit=10)
        assert page.items == []
        with pytest.raises(DBAPIError):
            await observe_signals(
                session,
                owner_id,
                [
                    RawSignal(
                        channel="hn",
                        source_url="https://news.example.test/cross-tenant",
                        source_text="cross tenant",
                        mentions=(),
                        strength=0.1,
                        observed_at=NOW,
                        metadata={},
                    )
                ],
                watched=[],
                now=NOW,
            )

    async with _app_role_session(jobs_database, owner_id) as session:
        await unwatch_company(session, owner_id, company.id)
        assert await list_companies(session, owner_id) == []


async def test_signal_adapters_are_opt_in_and_make_no_construction_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/robots.txt"):
            return httpx.Response(200, content=b"User-agent: *\nAllow: /\n")
        if request.url.host == "hn.algolia.com":
            tags = request.url.params.get("tags", "")
            if "author_" in tags:
                return httpx.Response(
                    200,
                    json={
                        "hits": [
                            {
                                "objectID": "10",
                                "title": "Ask HN: Who is hiring? (December 2026)",
                                "url": None,
                                "author": HN_THREAD_AUTHOR,
                                "created_at": "2026-12-01T16:01:40Z",
                                "points": 240,
                                "num_comments": 307,
                                "_tags": ["story", f"author_{HN_THREAD_AUTHOR}"],
                            }
                        ]
                    },
                )
            if tags == HN_JOB_TAG:
                return httpx.Response(
                    200,
                    json={
                        "hits": [
                            {
                                "objectID": "11",
                                "title": "Acme Synthetic is hiring engineers",
                                "url": "https://careers.example.test/acme/engineer",
                                "author": "acme-poster",
                                "created_at": "2026-12-08T08:00:00Z",
                                "_tags": [HN_JOB_TAG, "author_acme-poster"],
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "1",
                            "title": "Acme Synthetic is hiring engineers",
                            "url": "https://news.example.test/hn-story",
                            "author": "acme-poster",
                            "created_at": "2026-12-08T08:00:00Z",
                            "_tags": ["story"],
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            content=(
                b"<?xml version='1.0'?><rss><channel><item>"
                b"<title>Globex Synthetic raises a round</title>"
                b"<link>https://funding.example.test/globex</link>"
                b"<pubDate>Mon, 08 Dec 2026 08:00:00 GMT</pubDate>"
                b"<description>Globex Synthetic announced funding.</description>"
                b"</item></channel></rss>"
            ),
        )

    registry = build_signal_registry(
        "ops@hireex.example",
        watched=["Acme Synthetic", "Globex Synthetic"],
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )
    assert requests == []
    assert isinstance(registry.adapters["hn"], HackerNewsSignalAdapter)
    assert HN_ENDPOINT == "https://hn.algolia.com/api/v1/search_by_date"

    summary = await registry.collect(
        [SignalFetchRequest(channel="hn", query="hiring")]
    )
    assert {signal.metadata["object_id"] for signal in summary.signals} == {"1", "10", "11"}
    by_id = {signal.metadata["object_id"]: signal for signal in summary.signals}
    story = by_id["1"]
    assert story.channel == "hn"
    assert story.mentions == ("Acme Synthetic",)
    assert story.source_url == "https://news.example.test/hn-story"
    assert "Acme Synthetic is hiring engineers" in story.source_text
    assert story.metadata["author"] == "acme-poster"
    assert story.metadata["title"] == "Acme Synthetic is hiring engineers"
    assert story.observed_at == datetime(2026, 12, 8, 8, tzinfo=UTC)
    thread = by_id["10"]
    assert thread.source_url == f"{HN_ITEM}10"
    assert thread.metadata["author"] == HN_THREAD_AUTHOR
    job = by_id["11"]
    assert job.source_url == "https://careers.example.test/acme/engineer"
    assert job.metadata["author"] == "acme-poster"
    hn_queries = [request.url for request in requests if request.url.host == "hn.algolia.com"]
    assert any(
        "author_whoishiring" in url.params.get("tags", "") for url in hn_queries
    )
    assert any(url.params.get("tags") == HN_JOB_TAG for url in hn_queries)

    funding = await registry.collect(
        [
            SignalFetchRequest(
                channel="funding_rss",
                feed="https://funding.example.test/feed.xml",
            )
        ]
    )
    assert len(funding.signals) == 1
    assert funding.signals[0].mentions == ("Globex Synthetic",)
    assert funding.signals[0].observed_at == datetime(2026, 12, 8, 8, tzinfo=UTC)


async def _verifier(request: Any, session: Any) -> User | None:
    raw = request.headers.get("x-test-user")
    if not raw:
        return None
    try:
        identifier = UUID(raw)
    except ValueError:
        return None
    return await session.get(User, identifier)


def _app(database_url: str, data_dir: Path) -> Any:
    app = create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-agent-data",
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )
    app.include_router(agent_data_router)
    return app


async def test_agent_routes_are_grounded_bounded_and_explicit(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _posting_id()
    app = _app(jobs_database, tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        watched = await client.post(
            "/api/agent/companies",
            json={"name": "Acme Synthetic", "source": "greenhouse", "slug": "acme-synthetic"},
        )
        assert watched.status_code == 200, watched.text
        company_id = watched.json()["id"]
        assert (await client.get("/api/agent/companies")).json()["items"][0]["id"] == company_id

        invalid = await client.post(
            "/api/agent/queries", json={"text": "x", "intent": "free_form", "channel": "web_search"}
        )
        assert invalid.status_code == 400

        planned = await client.post(
            "/api/agent/queries",
            json={"text": "acme backend", "intent": "seed", "channel": "web_search"},
        )
        assert planned.status_code == 200, planned.text
        query_id = planned.json()["items"][0]["id"]
        assert planned.json()["items"][0]["fired_at"] is None

        fired = await client.post(f"/api/agent/queries/{query_id}/fire")
        assert fired.status_code == 200, fired.text
        assert fired.json()["status"] == "not_configured"

        probe = await client.post(
            "/api/agent/probes/resolve",
            json={"kind": "relevance_gate", "payload": {"posting_id": str(posting_id)}},
        )
        assert probe.status_code == 200, probe.text
        assert probe.json()["status"] == "not_configured"

        hunt = await client.post("/api/agent/hunts", json={})
        assert hunt.status_code == 200, hunt.text
        run_id = hunt.json()["run_id"]
        recorded = await client.post(
            f"/api/agent/hunts/{run_id}/results",
            json={"posting_id": str(posting_id)},
        )
        assert recorded.status_code == 200, recorded.text
        assert recorded.json()["source"] == "greenhouse"

        bad_cursor = await client.get("/api/agent/signals", params={"cursor": "bad"})
        assert bad_cursor.status_code == 400

        # Signals are observations written by the pipeline, not by users.
        assert (await client.post("/api/agent/signals", json={})).status_code == 405

    async with _app_role_session(jobs_database, user_id) as session:
        signals = [
            _signal(f"https://news.example.test/route-{index}",
                    observed_at=NOW + timedelta(minutes=index))
            for index in range(5)
        ]
        await observe_signals(
            session, user_id, signals, watched=["Acme Synthetic"], now=NOW
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        first = await client.get("/api/agent/signals", params={"limit": 2, "channel": "hn"})
        assert first.status_code == 200, first.text
        body = first.json()
        assert len(body["items"]) == 2
        assert body["next_cursor"]
        second = await client.get(
            "/api/agent/signals",
            params={"limit": 2, "channel": "hn", "cursor": body["next_cursor"]},
        )
        assert second.status_code == 200, second.text
        first_ids = {item["id"] for item in body["items"]}
        assert first_ids.isdisjoint({item["id"] for item in second.json()["items"]})

        exported = await client.get("/api/agent/signals/export.csv", params={"channel": "hn"})
        assert exported.status_code == 200, exported.text
        assert exported.headers["content-type"].startswith("text/csv")
        rows = list(csv.DictReader(io.StringIO(exported.text)))
        assert rows and {row["channel"] for row in rows} == {"hn"}

        # Public HN collection needs no API key: the default factory in
        # create_app is now present. The route is exercised below with a
        # fake-transport factory so no live request is made in this test.
        assert getattr(app.state, "signal_registry_factory", None) is not None

        def _hn_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/robots.txt"):
                return httpx.Response(200, content=b"User-agent: *\nAllow: /\n")
            assert request.url.host == "hn.algolia.com"
            tags = request.url.params.get("tags", "")
            payload = {
                "hits": [
                    {
                        "objectID": "1",
                        "title": "Acme Synthetic is hiring engineers",
                        "url": "https://news.example.test/hn-story",
                        "author": "acme-poster",
                        "created_at": "2026-12-08T08:00:00Z",
                        "_tags": ["story"],
                    }
                ]
            }
            if "author_" in tags:
                payload = {
                    "hits": [
                        {
                            "objectID": "10",
                            "title": "Ask HN: Who is hiring? (December 2026)",
                            "url": None,
                            "author": HN_THREAD_AUTHOR,
                            "created_at": "2026-12-01T16:01:40Z",
                            "points": 240,
                            "num_comments": 307,
                            "_tags": ["story", f"author_{HN_THREAD_AUTHOR}"],
                        }
                    ]
                }
            elif tags == HN_JOB_TAG:
                payload = {
                    "hits": [
                        {
                            "objectID": "11",
                            "title": "Globex Synthetic is hiring engineers",
                            "url": "https://careers.example.test/globex/engineer",
                            "author": "globex-poster",
                            "created_at": "2026-12-08T08:00:00Z",
                            "_tags": [HN_JOB_TAG],
                        }
                    ]
                }
            return httpx.Response(200, json=payload)

        app.state.signal_registry_factory = lambda contact, watched: build_signal_registry(
            contact,
            watched,
            transport=httpx.MockTransport(_hn_handler),
            clock=lambda: NOW,
        )
        collect = await client.post(
            "/api/agent/signals/collect", json={"channel": "hn", "query": "hiring"}
        )
        assert collect.status_code == 200, collect.text
        body = collect.json()
        assert body["status"] == "collected", body
        # The Acme hit resolves to the persisted watched company; the others
        # carry no mention of it and stay unresolved. Nothing is fabricated.
        by_resolution = {item["resolution"]: item for item in body["signals"]}
        assert by_resolution["resolved"]["company_id"] == company_id
        unresolved = [
            item for item in body["signals"] if item["resolution"] == "unresolved"
        ]
        assert len(unresolved) == 2
        assert all(item["channel"] == "hn" for item in body["signals"])
        listed = await client.get("/api/agent/signals", params={"channel": "hn"})
        assert listed.status_code == 200, listed.text
        listing = listed.json()
        texts = " ".join(item["source_text"] for item in listing["items"])
        assert "Acme Synthetic is hiring engineers" in texts
        assert any(
            item["source_url"] == "https://careers.example.test/globex/engineer"
            for item in listing["items"]
        )
        assert {item["channel"] for item in listing["items"]} == {"hn"}

        # Re-collecting the same stories creates no duplicates.
        again = await client.post(
            "/api/agent/signals/collect", json={"channel": "hn", "query": "hiring"}
        )
        assert again.status_code == 200, again.text
        assert again.json()["observed"] == 0
        assert again.json()["deduplicated"] >= 1

        # An unknown channel is rejected by pydantic before any collection.
        bad = await client.post(
            "/api/agent/signals/collect", json={"channel": "web_search", "query": "hiring"}
        )
        assert bad.status_code == 422


async def test_probe_and_signal_routes_honor_injected_clients(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    app = _app(jobs_database, tmp_path)
    model = _Model({"answer": True, "model": "synthetic", "tokens": 4})
    app.state.agent_probe_model = model
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        first = await client.post(
            "/api/agent/probes/resolve",
            json={"kind": "boot_decomposition", "payload": {"seed": 1}},
        )
        assert first.status_code == 200, first.text
        assert first.json()["status"] == "answered"
        again = await client.post(
            "/api/agent/probes/resolve",
            json={"kind": "boot_decomposition", "payload": {"seed": 1}},
        )
        assert again.json()["cached"] is True
        assert model.calls == 1

        listing = await client.get("/api/agent/probes", params={"kind": "boot_decomposition"})
        assert listing.status_code == 200, listing.text
        assert listing.json()["facets"]["kinds"]["boot_decomposition"] == 1


async def test_agent_tables_are_forced_rls_with_app_grants(jobs_database: str) -> None:
    async with session_scope() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT relname, relrowsecurity, relforcerowsecurity "
                    "FROM pg_class WHERE relname = ANY(:names)"
                ),
                {
                    "names": [
                        "watched_companies",
                        "agent_signals",
                        "agent_signal_consumptions",
                        "agent_queries",
                        "agent_probes",
                        "hunt_results",
                    ]
                },
            )
        ).all()
    assert len(rows) == 6
    assert all(enabled and forced for _, enabled, forced in rows)
    async with session_scope() as session:
        grants = await session.scalar(
            text(
                "SELECT count(*) FROM information_schema.role_table_grants "
                "WHERE grantee = 'hireex_app' AND table_name LIKE 'agent_%'"
                " OR grantee = 'hireex_app' AND table_name IN "
                "('watched_companies', 'hunt_results')"
            )
        )
    assert grants and grants >= 6


def test_migration_links_previous_revision() -> None:
    source = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "0011_agent_data.py"
    ).read_text()
    assert 'revision: str = "0011_agent_data"' in source
    assert 'down_revision: str | None = "0010_scoring_hash"' in source
