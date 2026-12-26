from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.routes.ingest import router as ingest_router
from app.settings_store import SettingsPatch, SettingsStore, SourceBoards
from app.tables.identity import User
from domain.sources import FetchRequest, RawPosting, SourceReport
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import jobs_database as jobs_database

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)


async def _create_user() -> UUID:
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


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
            jwt_secret="synthetic-secret-only-for-ingest",
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )
    app.include_router(ingest_router)
    return app


def _raw() -> RawPosting:
    return RawPosting(
        source="remoteok",
        source_job_id="ingest-1",
        url="https://remoteok.example.test/jobs/ingest-1",
        title="Senior Backend Engineer",
        company="Synthetic Remote",
        location="Remote",
        work_type="remote",
        salary_min=None,
        salary_max=None,
        salary_currency=None,
        salary_period=None,
        keywords=("python",),
        description="Real-shaped posting used by the route test.",
        attribution="RemoteOK",
        posted_at=NOW,
        collected_at=NOW,
    )


class _FakeRegistry:
    def __init__(self, report: SourceReport) -> None:
        self.report = report
        self.requests: list[FetchRequest] = []

    async def __aenter__(self) -> _FakeRegistry:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def collect(self, requests: Any) -> SourceReport:
        self.requests = list(requests)
        return self.report


async def test_ingest_route_collects_and_persists(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = await _create_user()
    store = SettingsStore(tmp_path)
    await store.update(user_id, SettingsPatch(sources={"remoteok": True}))
    registry = _FakeRegistry(SourceReport((_raw(),), (), 1))
    import app.routes.ingest as ingest_module

    monkeypatch.setattr(ingest_module, "build_registry", lambda *a, **k: registry)
    app = _app(jobs_database, tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post("/api/ingest/run")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["accepted"] == 1
    assert payload["by_source"] == {"remoteok": 1}
    assert payload["failures"] == []
    assert registry.requests == [FetchRequest(source="remoteok")]

    async with session_scope(user_id=user_id) as session:
        visible = await session.scalar(
            text("SELECT count(*) FROM job_postings WHERE source = 'remoteok'")
        )
    assert visible == 1


async def test_ingest_route_reports_an_unconfigured_board(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = await _create_user()
    store = SettingsStore(tmp_path)
    await store.update(user_id, SettingsPatch(sources={"greenhouse": True}))
    import app.routes.ingest as ingest_module

    monkeypatch.setattr(
        ingest_module,
        "build_registry",
        lambda *a, **k: _FakeRegistry(SourceReport((), (), 0)),
    )
    app = _app(jobs_database, tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post("/api/ingest/run")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["accepted"] == 0
    assert payload["failures"] == [
        {"source": "greenhouse", "reason": "no board configured", "refused": False}
    ]


def test_requests_for_includes_registered_plugin_sources() -> None:
    from app.routes.ingest import _requests_for
    from app.settings_store import UserSettings
    from domain.sources.registry import (
        AdapterEntry,
        register_adapter,
        unregister_adapter,
    )

    slug_entry = AdapterEntry(
        name="zz_probe_board",
        label="Probe Board",
        description="A test-only slug board.",
        slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
        factory=lambda runtime: runtime,
    )
    register_adapter(slug_entry)
    try:
        settings = UserSettings.model_validate(
            {
                "sources": {"greenhouse": True, "zz_probe_board": True},
                "source_boards": {
                    "greenhouse": ["acme"],
                    "zz_probe_board": ["beta"],
                },
            }
        )
        requests, failures = _requests_for(settings)
        assert failures == []
        assert requests == [
            FetchRequest(source="greenhouse", slug="acme"),
            FetchRequest(source="zz_probe_board", slug="beta"),
        ]
    finally:
        unregister_adapter("zz_probe_board")


def test_source_boards_reject_malformed_and_duplicate_tokens() -> None:
    assert SourceBoards(greenhouse=["acme-labs"]).greenhouse == ["acme-labs"]
    with pytest.raises(ValueError):
        SourceBoards(greenhouse=["bad token"])
    with pytest.raises(ValueError):
        SourceBoards(lever=["acme", "acme"])
    with pytest.raises(ValueError):
        SourceBoards(greenhouse=[f"acme-{index}" for index in range(21)])


async def test_manual_and_discovery_share_admitted_jobicy_cadence(
    identity_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.routes.ingest as ingest_module
    import app.services.discovery as discovery_module
    from app.services.source_sync import PostgresSourceSync
    from domain.sources import build_registry as real_build_registry

    user_id = await _create_user()
    second_user_id = await _create_user()
    store = SettingsStore(tmp_path)
    for identifier in (user_id, second_user_id):
        await store.update(identifier, SettingsPatch(sources={"jobicy": True}))
    fetched: list[str] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        fetched.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        assert request.url.host == "jobicy.com" and request.url.path == "/api/jobs"
        return httpx.Response(200, json={
            "success": True, "hasMore": False, "nextCursor": None,
            "jobs": [{
                "id": 77, "url": "https://jobicy.com/jobs/77-synthetic",
                "jobTitle": "Synthetic Platform Engineer", "companyName": "Synthetic Lab",
                "jobDescription": "<p>Build synthetic services.</p><script>unsafe</script>",
            }],
        })

    async def no_wait(_seconds: float) -> None:
        pass

    sync_time = NOW.replace(minute=1)

    def factory(contact: str, **kwargs: Any):
        assert isinstance(kwargs["sync_policy"], PostgresSourceSync)
        kwargs.update(
            transport=httpx.MockTransport(upstream), clock=lambda: sync_time, sleep=no_wait
        )
        return real_build_registry(contact, **kwargs)

    monkeypatch.setattr(ingest_module, "build_registry", factory)
    monkeypatch.setattr(discovery_module, "build_registry", factory)
    app = _app(identity_database, tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post("/api/ingest/run")
    assert response.status_code == 200, response.text
    assert response.json()["accepted"] == 1
    assert response.json()["by_source"] == {"jobicy": 1}
    async with session_scope(user_id=user_id) as session:
        posting = (await session.execute(text(
            "SELECT url, attribution, description FROM job_postings WHERE source = 'jobicy'"
        ))).one()
    assert posting.url == "https://jobicy.com/jobs/77-synthetic"
    assert posting.attribution == "Jobicy"
    assert posting.description == "Build synthetic services."

    service = discovery_module.DiscoveryService(store, clock=lambda: sync_time)
    run = await service.start(second_user_id)
    result = await service.execute(second_user_id, run.id)
    assert result.requests_made == 0 and result.accepted == 0
    assert result.failures[0].source == "jobicy"
    assert "deferred" in result.failures[0].reason
    assert len(fetched) == 2

