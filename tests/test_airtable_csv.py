"""Airtable shared-view CSV import without an API key.

The Goozali export has no header row, so the adapter reads its columns by
position. These tests use synthetic copies of that shape and a fake ingest
service; no network or Airtable API is involved.
"""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.routes.ingest import router as ingest_router
from app.tables.identity import User
from domain.sources import SourceFailureInfo
from domain.sources.airtable import AirtableAdapter
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import jobs_database as jobs_database

GOOZALI_HEADERLESS = (
    "8/12/2026,Business Development,Head of Growth & Partnerships,"
    "BlackEdge Labs,internet,Security,Software Development,"
    "https://blackedge.co.il/careers/jobs/head-of-growth-partnerships/\n"
)


def test_from_csv_maps_the_goozali_shared_view_columns() -> None:
    postings = AirtableAdapter.from_csv(GOOZALI_HEADERLESS)

    assert len(postings) == 1
    posting = postings[0]
    assert posting.source == "airtable"
    assert posting.attribution == "Airtable shared view CSV"
    assert posting.title == "Head of Growth & Partnerships"
    assert posting.company == "BlackEdge Labs"
    assert posting.url == (
        "https://blackedge.co.il/careers/jobs/head-of-growth-partnerships/"
    )
    assert posting.keywords == ("internet", "Security", "Software Development")
    assert posting.location is None
    assert posting.work_type is None
    assert posting.salary_min is None
    assert posting.salary_currency is None
    assert "Head of Growth & Partnerships" in posting.description
    assert "internet, Security, Software Development" in posting.description
    assert posting.posted_at == datetime(2026, 12, 8, tzinfo=UTC)
    expected_id = hashlib.sha256(posting.url.encode("utf-8")).hexdigest()[:16]
    assert posting.source_job_id == expected_id


def test_from_csv_handles_quoted_fields_bom_and_blank_lines() -> None:
    text = (
        "\ufeff"
        '8/12/2026,Engineering,"Senior Engineer, Platform",Acme,internet,'
        '"Remote, Hybrid",https://acme.example/jobs/1\n'
        "\n"
        "9/12/2026,Design,Product Designer,Acme,design,https://acme.example/jobs/2\n"
    )

    postings = AirtableAdapter.from_csv(text)

    assert [posting.title for posting in postings] == [
        "Senior Engineer, Platform",
        "Product Designer",
    ]
    assert postings[0].company == "Acme"
    assert postings[0].keywords == ("internet", "Remote", "Hybrid")
    assert postings[1].keywords == ("design",)
    assert postings[1].posted_at == datetime(2026, 12, 9, tzinfo=UTC)


def test_from_csv_skips_rows_without_title_or_valid_url() -> None:
    text = (
        "8/12/2026,Engineering,,Acme,internet,https://acme.example/jobs/1\n"
        "8/12/2026,Engineering,No URL,Acme,internet\n"
        "8/12/2026,Engineering,Not HTTP,Acme,internet,ftp://acme.example/jobs/2\n"
        "8/12/2026,Engineering,Valid Role,Acme,internet,https://acme.example/jobs/3\n"
    )

    postings = AirtableAdapter.from_csv(text)

    assert [posting.title for posting in postings] == ["Valid Role"]


def test_from_csv_date_is_day_first_and_custom_source_and_attribution() -> None:
    postings = AirtableAdapter.from_csv(
        GOOZALI_HEADERLESS, source="airtable-csv", attribution="Owner paste"
    )

    assert postings[0].source == "airtable-csv"
    assert postings[0].attribution == "Owner paste"
    assert postings[0].posted_at == datetime(2026, 12, 8, tzinfo=UTC)
    assert postings[0].posted_at.month == 12
    assert postings[0].posted_at.day == 8


def test_from_csv_returns_nothing_for_an_empty_document() -> None:
    assert AirtableAdapter.from_csv("") == []
    assert AirtableAdapter.from_csv("\n\n\n") == []


def test_from_csv_strict_rejects_unbalanced_quote() -> None:
    malformed = '8/12/2026,Engineering,"Senior Engineer,Acme,internet,https://acme.example/1\n'
    with pytest.raises(csv.Error):
        AirtableAdapter.from_csv(malformed)


def test_from_csv_rejects_control_characters_in_title_company_and_tags() -> None:
    text = (
        "8/12/2026,Engineering,Bad\x00Title,Acme,internet,https://acme.example/1\n"
        "8/12/2026,Engineering,Good Role,Bad\x01Company,internet,https://acme.example/2\n"
        "8/12/2026,Engineering,Clean Role,Acme,bad\x02tag,https://acme.example/3\n"
        "8/12/2026,Engineering,Kept Role,Acme,internet,https://acme.example/4\n"
    )
    postings = AirtableAdapter.from_csv(text)
    assert [posting.title for posting in postings] == ["Kept Role"]
    assert all(
        "\x00" not in posting.title
        and "\x00" not in posting.company
        and "\x01" not in posting.company
        for posting in postings
    )


def test_from_csv_rejects_lone_surrogate_url_without_unicode_error() -> None:
    text = (
        "8/12/2026,Engineering,Surrogate Role,Acme,internet,https://acme.example/\ud800\n"
        "8/12/2026,Engineering,Kept Role,Acme,internet,https://acme.example/2\n"
    )
    postings = AirtableAdapter.from_csv(text)
    assert [posting.title for posting in postings] == ["Kept Role"]
    assert all("\ud800" not in posting.url for posting in postings)


def test_from_csv_rejects_lone_surrogates_in_title_company_and_tags() -> None:
    hostile = (
        "8/12/2026,Engineering,Bad\ud800Title,Acme,internet,https://acme.example/1\n"
        "8/12/2026,Engineering,Good Role,Bad\ud800Company,internet,https://acme.example/2\n"
        "8/12/2026,Engineering,Clean Role,Acme,bad\ud800tag,https://acme.example/3\n"
        "8/12/2026,Engineering,Kept Role,Acme,internet,https://acme.example/4\n"
    )
    postings = AirtableAdapter.from_csv(hostile)
    assert [posting.title for posting in postings] == ["Kept Role"]
    for posting in postings:
        for value in (
            posting.title,
            posting.company,
            posting.url,
            posting.description,
            *posting.keywords,
        ):
            value.encode("utf-8")


def test_from_csv_preserves_ipv6_brackets_in_canonical_url() -> None:
    text = (
        "8/12/2026,Engineering,IPv6 Role,Acme,internet,"
        "https://[::1]:8080/job\n"
    )
    postings = AirtableAdapter.from_csv(text)
    assert len(postings) == 1
    assert postings[0].url == "https://[::1]:8080/job"
    assert "[::1]" in postings[0].url


def test_from_csv_normalizes_default_port_in_canonical_url() -> None:
    text = (
        "8/12/2026,Engineering,Port Role,Acme,internet,https://acme.example:443/job\n"
        "9/12/2026,Engineering,Port Role,Acme,internet,https://acme.example/job\n"
    )
    postings = AirtableAdapter.from_csv(text)
    assert len(postings) == 1
    assert postings[0].url == "https://acme.example/job"


def test_from_csv_rejects_short_row_whose_title_is_the_url() -> None:
    short = "8/12/2026,https://acme.example/1,https://acme.example/1\n"
    good = "8/12/2026,Engineering,Valid Role,Acme,internet,https://acme.example/2\n"
    postings = AirtableAdapter.from_csv(short + good)
    assert [posting.title for posting in postings] == ["Valid Role"]


def test_from_csv_dedups_canonical_url_host_case() -> None:
    text = (
        "8/12/2026,Engineering,Role One,Acme,internet,https://ACME.example/1\n"
        "9/12/2026,Engineering,Role One,Acme,internet,https://acme.example/1\n"
    )
    postings = AirtableAdapter.from_csv(text)
    assert len(postings) == 1
    assert postings[0].url == "https://acme.example/1"


def test_from_csv_accepts_field_larger_than_default_limit() -> None:
    big = "x" * 200_000
    text = (
        "8/12/2026,Engineering,Valid Role,Acme,internet,"
        f"https://acme.example/1,{big}\n"
    )
    postings = AirtableAdapter.from_csv(text)
    assert len(postings) == 1
    assert postings[0].title == "Valid Role"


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
            jwt_secret="synthetic-secret-only-for-airtable-csv",
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )
    app.include_router(ingest_router)
    return app


class _FakeIngestService:
    calls: list[dict[str, Any]] = []

    def __init__(self, *, settings: Any) -> None:
        self.settings = settings

    async def ingest(self, user_id: UUID, postings: Any, run: Any) -> Any:
        captured = list(postings)
        self.__class__.calls.append(
            {"user_id": user_id, "postings": captured, "run": run}
        )
        return SimpleNamespace(
            accepted=len(captured),
            exact_duplicates=0,
            linked=0,
            invalid=0,
            failures=(),
        )


async def test_airtable_csv_route_feeds_postings_through_ingest_service(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeIngestService.calls.clear()
    import app.routes.ingest as ingest_module

    monkeypatch.setattr(ingest_module, "IngestService", _FakeIngestService)
    user_id = await _create_user()
    app = _app(jobs_database, tmp_path)
    csv_text = (
        GOOZALI_HEADERLESS
        + "9/12/2026,Design,Product Designer,Acme,design,https://acme.example/jobs/2\n"
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(
            "/api/ingest/airtable-csv", json={"csv": csv_text}
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["accepted"] == 2
    assert payload["exact_duplicates"] == 0
    assert payload["linked"] == 0
    assert payload["invalid"] == 0
    assert payload["requests_made"] == 0
    assert payload["by_source"] == {"airtable": 2}
    assert payload["failures"] == []

    assert len(_FakeIngestService.calls) == 1
    call = _FakeIngestService.calls[0]
    assert call["user_id"] == user_id
    assert [posting.title for posting in call["postings"]] == [
        "Head of Growth & Partnerships",
        "Product Designer",
    ]
    assert call["run"].observed_at.tzinfo is not None


async def test_airtable_csv_route_rejects_an_empty_payload(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeIngestService.calls.clear()
    import app.routes.ingest as ingest_module

    monkeypatch.setattr(ingest_module, "IngestService", _FakeIngestService)
    user_id = await _create_user()
    app = _app(jobs_database, tmp_path)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(
            "/api/ingest/airtable-csv", json={"csv": "   \n  "}
        )

    assert response.status_code == 422
    assert json.loads(response.text)["detail"] == "csv must not be empty"
    assert _FakeIngestService.calls == []


async def test_airtable_csv_route_rejects_malformed_csv_syntax(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeIngestService.calls.clear()
    import app.routes.ingest as ingest_module

    monkeypatch.setattr(ingest_module, "IngestService", _FakeIngestService)
    user_id = await _create_user()
    app = _app(jobs_database, tmp_path)
    malformed = '8/12/2026,Engineering,"Senior Engineer,Acme,internet,https://acme.example/1\n'

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(
            "/api/ingest/airtable-csv", json={"csv": malformed}
        )

    assert response.status_code == 422, response.text
    assert json.loads(response.text)["detail"] == "csv is malformed"
    assert _FakeIngestService.calls == []


async def test_airtable_csv_route_rejects_nonempty_csv_with_zero_valid_postings(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeIngestService.calls.clear()
    import app.routes.ingest as ingest_module

    monkeypatch.setattr(ingest_module, "IngestService", _FakeIngestService)
    user_id = await _create_user()
    app = _app(jobs_database, tmp_path)
    no_valid = (
        "8/12/2026,Engineering,,Acme,internet,https://acme.example/jobs/1\n"
        "8/12/2026,Engineering,No URL,Acme,internet\n"
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(
            "/api/ingest/airtable-csv", json={"csv": no_valid}
        )

    assert response.status_code == 422, response.text
    detail = json.loads(response.text)["detail"]
    assert "no valid postings" in detail.casefold()
    assert _FakeIngestService.calls == []


AIrtable_URL = (
    "https://airtable.com/appwewqLk7iUY4azc/shrQBuWjXd0YgPqV6/tblnk93ouV3B2ce9b"
)


class _FakeRegistry:
    def __init__(self, report: Any) -> None:
        self._report = report
        self.requests: list[Any] = []

    async def __aenter__(self) -> _FakeRegistry:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def collect(self, requests: Any) -> Any:
        self.requests.append(requests)
        return self._report


def _fake_posting(title: str, url: str, source: str = "airtable") -> Any:
    return SimpleNamespace(
        source=source,
        source_job_id=url,
        url=url,
        title=title,
        company="Acme Synthetic",
        description=title,
    )


def _registry_factory(report: Any, seen: dict[str, Any]) -> Any:
    instance = _FakeRegistry(report)

    def factory(*args: Any, **kwargs: Any) -> _FakeRegistry:
        seen["args"] = args
        seen["kwargs"] = kwargs
        return instance

    return factory


async def test_ingest_url_route_success_merges_truthfully(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeIngestService.calls.clear()
    import app.routes.ingest as ingest_module

    monkeypatch.setattr(ingest_module, "IngestService", _FakeIngestService)
    # Real postings through from_csv give the full RawPosting shape; the fake
    # registry only carries them, persistence goes via the fake ingest service.
    csv_postings = tuple(AirtableAdapter.from_csv(
        "8/12/2026,Engineering,Synthetic Engineer,Acme,internet,https://acme.example/1\n"
        "9/12/2026,Design,Product Designer,Acme,design,https://acme.example/2\n"
    ))
    report = SimpleNamespace(
        postings=csv_postings,
        failures=(
            SourceFailureInfo("greenhouse", "budget exhausted", False),
        ),
        requests_made=1,
    )
    seen: dict[str, Any] = {}
    monkeypatch.setattr(ingest_module, "build_registry", _registry_factory(report, seen))

    def _budget(*args: Any, **kwargs: Any) -> Any:
        if args:
            return SimpleNamespace(max_requests=args[0])
        return SimpleNamespace(max_requests=kwargs.get("max_requests", 0))

    monkeypatch.setattr(ingest_module, "RequestBudget", _budget)
    user_id = await _create_user()
    app = _app(jobs_database, tmp_path)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(
            "/api/ingest/airtable-csv", json={"csv": AIrtable_URL}
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["accepted"] == 2
    assert payload["requests_made"] == 1
    assert payload["by_source"] == {"airtable": 2}
    assert payload["failures"] == [
        {"source": "greenhouse", "reason": "budget exhausted", "refused": False}
    ]
    assert len(_FakeIngestService.calls) == 1


async def test_ingest_url_route_invalid_url_is_422(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeIngestService.calls.clear()
    import app.routes.ingest as ingest_module

    monkeypatch.setattr(ingest_module, "IngestService", _FakeIngestService)
    user_id = await _create_user()
    app = _app(jobs_database, tmp_path)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(
            "/api/ingest/airtable-csv",
            json={"csv": "https://airtable.com/app-bad/shr-also-bad/tbl-bad"},
        )

    assert response.status_code == 422, response.text
    detail = json.loads(response.text)["detail"]
    assert "airtable" in detail.casefold()
    assert _FakeIngestService.calls == []


async def test_ingest_url_route_key_missing_or_upstream_failure_is_502(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeIngestService.calls.clear()
    import app.routes.ingest as ingest_module

    monkeypatch.setattr(ingest_module, "IngestService", _FakeIngestService)
    report = SimpleNamespace(
        postings=(),
        failures=(
            SimpleNamespace(source="airtable", reason="API key required", refused=False),
        ),
        requests_made=0,
    )
    seen: dict[str, Any] = {}
    monkeypatch.setattr(ingest_module, "build_registry", _registry_factory(report, seen))
    monkeypatch.setattr(ingest_module, "RequestBudget", lambda *a, **k: SimpleNamespace())
    user_id = await _create_user()
    app = _app(jobs_database, tmp_path)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(
            "/api/ingest/airtable-csv", json={"csv": AIrtable_URL}
        )

    assert response.status_code == 502, response.text
    assert _FakeIngestService.calls == []


async def test_ingest_url_route_zero_postings_is_502(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeIngestService.calls.clear()
    import app.routes.ingest as ingest_module

    monkeypatch.setattr(ingest_module, "IngestService", _FakeIngestService)
    report = SimpleNamespace(postings=(), failures=(), requests_made=1)
    seen: dict[str, Any] = {}
    monkeypatch.setattr(ingest_module, "build_registry", _registry_factory(report, seen))
    monkeypatch.setattr(ingest_module, "RequestBudget", lambda *a, **k: SimpleNamespace())
    user_id = await _create_user()
    app = _app(jobs_database, tmp_path)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(
            "/api/ingest/airtable-csv", json={"csv": AIrtable_URL}
        )

    assert response.status_code == 502, response.text
    assert _FakeIngestService.calls == []
