"""Tests for posting-text field structuring (Part C2, items 1-8) and synthetic eval."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import Table, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.main import app
from api.routes import posting_fields as pf_route
from core.agents.coordinator import ExtractionCascade, PostingTextStructurer
from core.db.models import User
from core.discovery.executor import execute_attempt
from core.discovery.limits import AttemptLimits
from core.discovery.models import (
    AttemptPhase,
    DiscoveryAttempt,
    DiscoveryAttemptEvent,
    DiscoverySchedule,
    EventLevel,
    LimitKind,
)
from core.discovery.service import enqueue_attempt, list_attempt_events
from core.posting_fields.model_client import (
    ModelCallRequest,
    ModelCallResponse,
    UserModelSelection,
)
from core.posting_fields.models import (
    STRUCTURED_FIELD_NAMES,
    PostingFieldRecord,
    StructuringStatus,
)
from core.posting_fields.service import (
    apply_user_correction,
    evaluate_fixture_accuracy,
    get_posting_fields,
    make_discovery_post_ingest_hook,
    merge_effective_fields,
    structure_postings_batch,
    structure_single_posting,
    validate_and_ground_extraction,
)


def _create_sqlite_tables(sync_conn: Any) -> None:
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS users ("
            "id CHAR(32) PRIMARY KEY, "
            "email VARCHAR(320) NOT NULL UNIQUE, "
            "is_admin BOOLEAN NOT NULL DEFAULT 0"
            ")"
        )
    )
    tables: list[Table] = [
        DiscoverySchedule.__table__,  # type: ignore[list-item]
        DiscoveryAttempt.__table__,  # type: ignore[list-item]
        DiscoveryAttemptEvent.__table__,  # type: ignore[list-item]
        PostingFieldRecord.__table__,  # type: ignore[list-item]
    ]
    SQLModel.metadata.create_all(sync_conn, tables=tables)


@pytest.fixture
async def db_env(
    tmp_path: Path,
) -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession]]]:
    # A file, not ``:memory:``: the attempt executor cancels its watcher
    # task when the work finishes, and a query cancelled mid-flight
    # invalidates the pooled connection. A fresh ``:memory:`` connection
    # is an empty database ("no such table"); a file keeps the schema.
    # StaticPool keeps the single shared connection the tests had before.
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'posting_fields.db'}",
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(_create_sqlite_tables)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield engine, maker
    finally:
        await engine.dispose()


async def _insert_user(
    maker: async_sessionmaker[AsyncSession],
    *,
    email: str,
) -> User:
    uid = uuid4()
    async with maker() as s:
        await s.execute(
            text("INSERT INTO users (id, email, is_admin) VALUES (:id, :email, 0)"),
            {"id": uid.hex, "email": email},
        )
        await s.commit()
    return User(id=uid, email=email, is_admin=False)


@asynccontextmanager
async def _api_client(
    maker: async_sessionmaker[AsyncSession],
    user: User,
) -> AsyncIterator[httpx.AsyncClient]:
    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


_LOCAL_MODEL = UserModelSelection(
    mode="local",
    base_url="http://localhost:11434",
    model="llama3.2",
)


# --------------------------------------------------------------------------- #
# Items 1 & 2: Fill backend fields from text; never invent; verbatim excerpts
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_items1_and_2_fills_grounded_fields_and_rejects_invented_values(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="ground@example.com")

    posting_text = (
        "Kestrel Labs is hiring a Senior Backend Engineer. "
        "Location: Remote across Europe. "
        "Compensation: EUR 105000 to 125000. "
        "Core tools: Python, FastAPI, PostgreSQL."
    )

    async def _mock_model(
        _sel: UserModelSelection,
        _req: ModelCallRequest,
    ) -> ModelCallResponse:
        return ModelCallResponse(
            fields={
                "role_title": "Senior Backend Engineer",
                "company_title": "Kestrel Labs",
                "role_location": "Remote across Europe",
                "work_type": "remote",
                "salary_min": 105000,
                "salary_max": 125000,
                "salary_currency": "EUR",
                "keywords_extracted": ["Python", "FastAPI", "PostgreSQL"],
            },
            evidence={
                "role_title": "Senior Backend Engineer",
                "company_title": "Kestrel Labs",
                "role_location": "Remote across Europe",
                "work_type": "Remote across Europe",
                "salary_min": "EUR 105000 to 125000",
                "salary_max": "EUR 105000 to 125000",
                "salary_currency": "EUR 105000",
                "keywords_extracted": "Python, FastAPI, PostgreSQL",
            },
            tokens_used=180,
            model_used="llama3.2",
        )

    async with maker() as s:
        rec = await structure_single_posting(
            s,
            user_id=user.id,
            posting_id=101,
            posting_text=posting_text,
            model_selection=_LOCAL_MODEL,
            model_caller=_mock_model,
        )
        await s.commit()

    assert rec.status == StructuringStatus.STRUCTURED.value
    assert rec.extracted_fields_json["role_title"] == "Senior Backend Engineer"
    assert rec.extracted_fields_json["company_title"] == "Kestrel Labs"
    assert rec.extracted_fields_json["work_type"] == "remote"
    assert rec.extracted_fields_json["salary_min"] == 105000
    assert rec.extracted_fields_json["salary_max"] == 125000
    assert rec.extracted_fields_json["salary_currency"] == "EUR"
    assert rec.evidence_json["salary_min"] == "EUR 105000 to 125000"

    # Hallucinated values whose evidence is NOT in the posting text are dropped to None.
    hallucinated_fields, hallucinated_evidence = validate_and_ground_extraction(
        {
            "role_title": "Senior Backend Engineer",
            "salary_min": 250000,
            "salary_currency": "USD",
        },
        {
            "role_title": "Senior Backend Engineer",
            "salary_min": "$250,000 base salary",  # Not in posting_text!
            "salary_currency": "",  # Missing excerpt!
        },
        posting_text,
    )
    assert hallucinated_fields["role_title"] == "Senior Backend Engineer"
    assert hallucinated_fields["salary_min"] is None
    assert hallucinated_fields["salary_currency"] is None
    assert "salary_min" not in hallucinated_evidence


# --------------------------------------------------------------------------- #
# Item 3: No model configured -> raw text usable, fields unknown, plain copy
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item3_no_model_configured_leaves_unknown_and_explains_plainly(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="nomodel@example.com")
    monkeypatch.setattr(
        "core.posting_fields.model_client.load_user_settings",
        lambda _uid: {},
    )

    called = False

    async def _should_not_run(
        _sel: UserModelSelection,
        _req: ModelCallRequest,
    ) -> ModelCallResponse:
        nonlocal called
        called = True
        return ModelCallResponse()

    async with maker() as s:
        rec = await structure_single_posting(
            s,
            user_id=user.id,
            posting_id=202,
            posting_text="Bramble Systems needs a Product Engineer.",
            model_caller=_should_not_run,
        )
        await s.commit()

    assert called is False
    assert rec.status == StructuringStatus.NO_MODEL.value
    assert all(rec.extracted_fields_json[k] is None for k in STRUCTURED_FIELD_NAMES)
    assert "Sources & AI" in (rec.status_message or "")

    async with _api_client(maker, user) as client:
        resp = await client.get("/posting-fields/202")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "no_model"
        assert "No AI model is configured" in body["status_message"]


# --------------------------------------------------------------------------- #
# Item 4: User correction wins and survives later re-runs
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item4_user_correction_wins_over_later_rerun(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="corrector@example.com")
    posting_text = "Osprey Cloud hiring Hybrid Staff Engineer in London."

    async def _mock_model(
        _sel: UserModelSelection,
        _req: ModelCallRequest,
    ) -> ModelCallResponse:
        return ModelCallResponse(
            fields={
                "role_title": "Staff Engineer",
                "company_title": "Osprey Cloud",
                "role_location": "London",
                "work_type": "hybrid",
            },
            evidence={
                "role_title": "Staff Engineer",
                "company_title": "Osprey Cloud",
                "role_location": "London",
                "work_type": "Hybrid",
            },
            tokens_used=120,
            model_used="llama3.2",
        )

    monkeypatch.setattr(pf_route, "_model_caller", _mock_model)
    monkeypatch.setattr(
        "core.posting_fields.service.resolve_user_model_selection",
        lambda _uid: _LOCAL_MODEL,
    )

    async with maker() as s:
        await structure_single_posting(
            s,
            user_id=user.id,
            posting_id=303,
            posting_text=posting_text,
            model_selection=_LOCAL_MODEL,
            model_caller=_mock_model,
        )
        await apply_user_correction(
            s,
            user_id=user.id,
            posting_id=303,
            corrections={"work_type": "remote", "role_location": "Remote (UK)"},
        )
        await s.commit()

    # Explicitly re-run through the API; user corrections MUST still win.
    async with _api_client(maker, user) as client:
        rerun = await client.post("/posting-fields/303/rerun")
        assert rerun.status_code == 200
        body = rerun.json()
        assert body["fields"]["work_type"] == "remote"
        assert body["fields"]["role_location"] == "Remote (UK)"
        assert body["fields"]["company_title"] == "Osprey Cloud"
        assert set(body["user_overridden_fields"]) == {"role_location", "work_type"}


# --------------------------------------------------------------------------- #
# Item 5: Processed once unless user asks to re-run one or all
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item5_processed_once_unless_explicit_rerun_one_or_all(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="once@example.com")
    calls: list[str] = []

    async def _counting_model(
        _sel: UserModelSelection,
        req: ModelCallRequest,
    ) -> ModelCallResponse:
        calls.append(req.posting_text)
        return ModelCallResponse(
            fields={"company_title": "Linden Forge"},
            evidence={"company_title": "Linden Forge"},
            tokens_used=50,
            model_used="llama3.2",
        )

    monkeypatch.setattr(pf_route, "_model_caller", _counting_model)
    monkeypatch.setattr(
        "api.routes.posting_fields.resolve_user_model_selection",
        lambda _uid: _LOCAL_MODEL,
    )
    monkeypatch.setattr(
        "core.posting_fields.service.resolve_user_model_selection",
        lambda _uid: _LOCAL_MODEL,
    )

    text_a = "Linden Forge seeks Backend Engineer."
    text_b = "Linden Forge seeks Data Engineer."

    async with maker() as s:
        await structure_single_posting(
            s,
            user_id=user.id,
            posting_id=401,
            posting_text=text_a,
            model_selection=_LOCAL_MODEL,
            model_caller=_counting_model,
        )
        # Second pass without force_rerun does NOT call the model again.
        await structure_single_posting(
            s,
            user_id=user.id,
            posting_id=401,
            posting_text=text_a,
            model_selection=_LOCAL_MODEL,
            model_caller=_counting_model,
        )
        await structure_single_posting(
            s,
            user_id=user.id,
            posting_id=402,
            posting_text=text_b,
            model_selection=_LOCAL_MODEL,
            model_caller=_counting_model,
        )
        await s.commit()
    assert len(calls) == 2

    async with _api_client(maker, user) as client:
        # Re-run ONE posting.
        r1 = await client.post("/posting-fields/401/rerun")
        assert r1.status_code == 200
        assert len(calls) == 3

        # Re-run ALL postings.
        r_all = await client.post("/posting-fields/rerun-all")
        assert r_all.status_code == 200
        assert r_all.json()["processed"] == 2
        assert len(calls) == 5


# --------------------------------------------------------------------------- #
# Item 6: Counts against Part A attempt token limits; marks rest unprocessed
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item6_counts_against_attempt_token_limit_and_marks_unprocessed(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="limitpf@example.com")

    async with maker() as s:
        attempt, _ = await enqueue_attempt(
            s,
            user.id,
            limits_override=AttemptLimits(
                max_duration_seconds=300,
                max_network_requests=50,
                max_model_tokens=150,
            ),
        )
        await s.commit()
        aid = attempt.id

    async def _token_spending_model(
        _sel: UserModelSelection,
        _req: ModelCallRequest,
    ) -> ModelCallResponse:
        return ModelCallResponse(
            fields={"company_title": "Kestrel Labs"},
            evidence={"company_title": "Kestrel Labs"},
            tokens_used=150,
            model_used="llama3.2",
        )

    class _TwoPostingAdapter:
        source_name = "remoteok"
        display_label = "Remote OK"

        async def search_jobs(
            self,
            query: str = "",
            location: str | None = None,
            limit: int = 25,
        ) -> list[dict[str, Any]]:
            del query, location, limit
            return [
                {"id": 501, "external_id": "501", "role_description": "Kestrel Labs role one."},
                {"id": 502, "external_id": "502", "role_description": "Kestrel Labs role two."},
            ]

        def parse_job_listing(self, raw: dict[str, Any]) -> SimpleNamespace:
            return SimpleNamespace(**raw)

    hook = make_discovery_post_ingest_hook(
        maker,
        model_selection_resolver=lambda _u: _LOCAL_MODEL,
        model_caller=_token_spending_model,
    )

    done = await execute_attempt(
        maker,
        aid,
        adapter_loader=lambda _u: [_TwoPostingAdapter()],
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
        post_ingest_hook=hook,
    )
    assert done is not None
    assert done.phase == AttemptPhase.LIMIT_REACHED.value
    assert done.limit_hit == LimitKind.TOKENS.value
    assert done.model_tokens_used == 150

    async with maker() as s:
        r1 = await get_posting_fields(s, user_id=user.id, posting_id=501)
        r2 = await get_posting_fields(s, user_id=user.id, posting_id=502)
    assert r1 is not None and r1.status == StructuringStatus.STRUCTURED.value
    assert r2 is not None and r2.status == StructuringStatus.UNPROCESSED_LIMIT.value


# --------------------------------------------------------------------------- #
# Item 7: Sends ONLY the posting's own text — no CV, profile, email, or notes
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item7_sends_only_posting_text_nothing_about_person(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="private-person@example.com")
    captured: list[ModelCallRequest] = []
    raw_posting = "Alder Metrics is hiring a Systems Engineer (Remote)."

    async def _capturing_model(
        _sel: UserModelSelection,
        req: ModelCallRequest,
    ) -> ModelCallResponse:
        captured.append(req)
        return ModelCallResponse(
            fields={"company_title": "Alder Metrics"},
            evidence={"company_title": "Alder Metrics"},
            tokens_used=40,
            model_used="llama3.2",
        )

    async with maker() as s:
        await structure_single_posting(
            s,
            user_id=user.id,
            posting_id=601,
            posting_text=raw_posting,
            model_selection=_LOCAL_MODEL,
            model_caller=_capturing_model,
        )
        await s.commit()

    assert len(captured) == 1
    req = captured[0]
    assert req.posting_text == raw_posting
    assert "private-person@example.com" not in req.system_prompt
    assert "private-person@example.com" not in req.posting_text
    assert str(user.id) not in req.system_prompt
    assert str(user.id) not in req.posting_text


# --------------------------------------------------------------------------- #
# Item 8: Failure on one posting is calm, contained, and logged on the attempt
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item8_single_posting_failure_contained_and_logged(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="contained@example.com")

    async with maker() as s:
        attempt, _ = await enqueue_attempt(s, user.id)
        await s.commit()
        aid = attempt.id

    async def _flaky_model(
        _sel: UserModelSelection,
        req: ModelCallRequest,
    ) -> ModelCallResponse:
        if "BROKEN_POSTING" in req.posting_text:
            raise ValueError("malformed model response")
        return ModelCallResponse(
            fields={"company_title": "Cobalt Meadow"},
            evidence={"company_title": "Cobalt Meadow"},
            tokens_used=60,
            model_used="llama3.2",
        )

    class _MixedAdapter:
        source_name = "greenhouse"
        display_label = "Greenhouse"

        async def search_jobs(
            self,
            query: str = "",
            location: str | None = None,
            limit: int = 25,
        ) -> list[dict[str, Any]]:
            del query, location, limit
            return [
                {"id": 701, "external_id": "701", "role_description": "BROKEN_POSTING text"},
                {"id": 702, "external_id": "702", "role_description": "Cobalt Meadow backend role."},
            ]

        def parse_job_listing(self, raw: dict[str, Any]) -> SimpleNamespace:
            return SimpleNamespace(**raw)

    hook = make_discovery_post_ingest_hook(
        maker,
        model_selection_resolver=lambda _u: _LOCAL_MODEL,
        model_caller=_flaky_model,
    )
    done = await execute_attempt(
        maker,
        aid,
        adapter_loader=lambda _u: [_MixedAdapter()],
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
        post_ingest_hook=hook,
    )
    assert done is not None
    assert done.phase == AttemptPhase.COMPLETED.value

    async with maker() as s:
        failed_rec = await get_posting_fields(s, user_id=user.id, posting_id=701)
        ok_rec = await get_posting_fields(s, user_id=user.id, posting_id=702)
        events = await list_attempt_events(s, aid)

    assert failed_rec is not None and failed_rec.status == StructuringStatus.FAILED.value
    assert ok_rec is not None and ok_rec.status == StructuringStatus.STRUCTURED.value
    assert ok_rec.extracted_fields_json["company_title"] == "Cobalt Meadow"
    assert any(
        ev.severity == EventLevel.ERROR.value and "701" in ev.message for ev in events
    )


# --------------------------------------------------------------------------- #
# Synthetic fixture accuracy report + coordinator replacement + migration
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_synthetic_fixture_accuracy_report(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    """Evaluate field structuring on synthetic postings and report field shares."""
    _, maker = db_env
    user = await _insert_user(maker, email="eval@example.com")

    fixtures: list[tuple[int, str, dict[str, Any], dict[str, Any], dict[str, str]]] = [
        (
            801,
            "Kestrel Labs is hiring a Senior Python Engineer. Remote (Europe). Salary: EUR 100000 - 120000. Skills: Python, FastAPI, PostgreSQL.",
            {
                "role_title": "Senior Python Engineer",
                "company_title": "Kestrel Labs",
                "role_location": "Remote (Europe)",
                "work_type": "remote",
                "salary_min": 100000,
                "salary_max": 120000,
                "salary_currency": "EUR",
                "keywords_extracted": ["Python", "FastAPI", "PostgreSQL"],
            },
            {
                "role_title": "Senior Python Engineer",
                "company_title": "Kestrel Labs",
                "role_location": "Remote (Europe)",
                "work_type": "remote",
                "salary_min": 100000,
                "salary_max": 120000,
                "salary_currency": "EUR",
                "keywords_extracted": ["Python", "FastAPI", "PostgreSQL"],
            },
            {
                "role_title": "Senior Python Engineer",
                "company_title": "Kestrel Labs",
                "role_location": "Remote (Europe)",
                "work_type": "Remote (Europe)",
                "salary_min": "EUR 100000 - 120000",
                "salary_max": "EUR 100000 - 120000",
                "salary_currency": "EUR 100000",
                "keywords_extracted": "Python, FastAPI, PostgreSQL",
            },
        ),
        (
            802,
            "Bramble Systems seeks a Frontend Engineer in Berlin (Hybrid). Stack: TypeScript, Next.js.",
            {
                "role_title": "Frontend Engineer",
                "company_title": "Bramble Systems",
                "role_location": "Berlin",
                "work_type": "hybrid",
                "salary_min": None,
                "salary_max": None,
                "salary_currency": None,
                "keywords_extracted": ["TypeScript", "Next.js"],
            },
            {
                "role_title": "Frontend Engineer",
                "company_title": "Bramble Systems",
                "role_location": "Berlin",
                "work_type": "hybrid",
                "salary_min": 95000,  # Model tries to invent salary -> stripped by grounder!
                "salary_max": None,
                "salary_currency": None,
                "keywords_extracted": ["TypeScript", "Next.js"],
            },
            {
                "role_title": "Frontend Engineer",
                "company_title": "Bramble Systems",
                "role_location": "Berlin",
                "work_type": "Hybrid",
                "salary_min": "EUR 95,000",  # Not in text -> dropped to None!
                "keywords_extracted": "TypeScript, Next.js",
            },
        ),
        (
            803,
            "Osprey Cloud is recruiting a Data Engineer on-site in London. Pay GBP 90000 to 105000. Uses SQL and Python.",
            {
                "role_title": "Data Engineer",
                "company_title": "Osprey Cloud",
                "role_location": "London",
                "work_type": "onsite",
                "salary_min": 90000,
                "salary_max": 105000,
                "salary_currency": "GBP",
                "keywords_extracted": ["SQL", "Python"],
            },
            {
                "role_title": "Data Engineer",
                "company_title": "Osprey Cloud",
                "role_location": "London",
                "work_type": "onsite",
                "salary_min": 90000,
                "salary_max": 105000,
                "salary_currency": "GBP",
                "keywords_extracted": None,  # Left unknown by model
            },
            {
                "role_title": "Data Engineer",
                "company_title": "Osprey Cloud",
                "role_location": "London",
                "work_type": "on-site",
                "salary_min": "GBP 90000 to 105000",
                "salary_max": "GBP 90000 to 105000",
                "salary_currency": "GBP 90000",
            },
        ),
    ]

    by_text = {row[1]: (row[3], row[4]) for row in fixtures}

    async def _fixture_model(
        _sel: UserModelSelection,
        req: ModelCallRequest,
    ) -> ModelCallResponse:
        flds, ev = by_text[req.posting_text]
        return ModelCallResponse(
            fields=flds,
            evidence=ev,
            tokens_used=80,
            model_used="llama3.2",
        )

    records = await structure_postings_batch(
        maker,
        user_id=user.id,
        postings=[(row[0], row[1]) for row in fixtures],
        model_selection=_LOCAL_MODEL,
        model_caller=_fixture_model,
    )
    preds = [merge_effective_fields(r.extracted_fields_json, r.user_overrides_json) for r in records]
    expected = [row[2] for row in fixtures]

    report = evaluate_fixture_accuracy(preds, expected)
    assert report.total_fields == 24
    assert report.correct_count == 23
    assert report.unknown_count == 1
    assert report.wrong_count == 0
    assert report.correct_share == pytest.approx(23 / 24, abs=1e-4)
    assert report.unknown_share == pytest.approx(1 / 24, abs=1e-4)
    assert report.wrong_share == 0.0


@pytest.mark.asyncio
async def test_coordinator_extraction_placeholder_replaced() -> None:
    assert ExtractionCascade is PostingTextStructurer
    structurer = ExtractionCascade(user_id=None)
    result = await structurer.extract("Kestrel Labs hiring Python Engineer.")
    assert result["status"] == "no_model"
    assert "No AI model is configured" in result["message"]


def test_posting_fields_migration_chains_from_alerts_migration() -> None:
    mig_path = (
        Path(__file__).resolve().parents[2]
        / "core"
        / "db"
        / "migrations"
        / "versions"
        / "2026_12_03_0003_posting_fields.py"
    )
    spec = importlib.util.spec_from_file_location("mig_pf", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "2026_12_03_0003"
    assert mod.down_revision == "2026_12_03_0002"
    src = mig_path.read_text(encoding="utf-8")
    assert "ENABLE ROW LEVEL SECURITY" in src


@pytest.mark.asyncio
async def test_b9_1_worker_runs_post_ingest_structuring_hook_automatically(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from core.discovery.worker import run_worker_iteration

    _, maker = db_env
    user = await _insert_user(maker, email="worker-hook@example.com")

    # Configure user's local model via the stored backend LLM keys (B9-2).
    monkeypatch.setattr(
        "core.posting_fields.model_client.load_user_settings",
        lambda _uid: {
            "backend": "ollama",
            "llm_local_base_url": "http://localhost:11434",
            "llm_local_model": "qwen2.5:7b",
        },
    )

    async def _fake_invoke(
        sel: UserModelSelection,
        req: ModelCallRequest,
    ) -> ModelCallResponse:
        assert sel.mode == "local"
        assert sel.model == "qwen2.5:7b"
        assert "Kestrel Labs" in req.posting_text
        return ModelCallResponse(
            fields={"role_title": "Staff Python Engineer", "company_title": "Kestrel Labs"},
            evidence={
                "role_title": "Staff Python Engineer",
                "company_title": "Kestrel Labs",
            },
            tokens_used=95,
            model_used="qwen2.5:7b",
        )

    monkeypatch.setattr("core.posting_fields.service.invoke_user_model", _fake_invoke)
    monkeypatch.setattr("core.posting_fields.model_client.invoke_user_model", _fake_invoke)

    async with maker() as s:
        attempt, _ = await enqueue_attempt(s, user.id)
        await s.commit()
        aid = attempt.id

    class _Adapter:
        source_name = "remoteok"
        display_label = "Remote OK"

        async def search_jobs(self, **_kw: Any) -> list[dict[str, Any]]:
            return [
                {
                    "id": 505,
                    "role_description": "Kestrel Labs is hiring a Staff Python Engineer.",
                }
            ]

        def parse_job_listing(self, raw: dict[str, Any]) -> Any:
            return SimpleNamespace(**raw)

    claimed = await run_worker_iteration(
        maker,
        adapter_loader=lambda _u: [_Adapter()],
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
    )
    assert claimed == aid

    async with maker() as s:
        rec = await get_posting_fields(s, user_id=user.id, posting_id=505)
        assert rec is not None
        assert rec.status == StructuringStatus.STRUCTURED.value
        assert rec.extracted_fields_json["role_title"] == "Staff Python Engineer"
        assert rec.model_used == "qwen2.5:7b"


def test_b9_2_and_f9_1_stored_llm_settings_adapter_and_ssrf_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.posting_fields.model_client import (
        InvalidModelBaseUrlError,
        adapt_stored_llm_settings,
        resolve_user_model_selection,
        validate_model_base_url,
    )

    # B9-2: PR #5 stored keys for local Ollama model resolve cleanly (not no_model).
    monkeypatch.setattr(
        "core.posting_fields.model_client.load_user_settings",
        lambda _uid: {
            "backend": "ollama",
            "llm_local_base_url": "http://localhost:11434/",
            "llm_local_model": "llama3.2",
        },
    )
    sel_local = resolve_user_model_selection(uuid4())
    assert sel_local.mode == "local"
    assert sel_local.is_configured is True
    assert sel_local.base_url == "http://localhost:11434"
    assert sel_local.model == "llama3.2"
    assert sel_local.api_key is None

    # Own-key stored settings resolve to mode='own_key'.
    sel_key = adapt_stored_llm_settings(
        {
            "backend": "openrouter",
            "openrouter_api_key": "sk-or-user-key",
            "model_default": "anthropic/claude-3.5-sonnet",
            "base_url": "https://openrouter.ai/api/v1/",
        }
    )
    assert sel_key.mode == "own_key"
    assert sel_key.is_configured is True
    assert sel_key.base_url == "https://openrouter.ai/api/v1"

    # Empty settings resolve to mode='none'.
    assert adapt_stored_llm_settings({}).mode == "none"

    # F9-1 & H9-5: SSRF validation policy (DNS-aware, offline via mocked getaddrinfo).
    import socket as _socket

    def _fake_getaddrinfo(
        host: str,
        port: Any,
        *args: Any,
        **kwargs: Any,
    ) -> list[Any]:
        del args, kwargs
        p = int(port or 80)
        mapping = {
            "openrouter.ai": [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("104.18.2.115", p))],
            "localhost": [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("127.0.0.1", p))],
            "127.0.0.1.nip.io": [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("127.0.0.1", p))],
            "169.254.169.254.nip.io": [
                (_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("169.254.169.254", p))
            ],
            "db": [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("172.18.0.2", p))],
            "redis": [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("172.18.0.3", p))],
        }
        if host in mapping:
            return mapping[host]
        raise _socket.gaierror(f"unresolvable test host: {host}")

    monkeypatch.setattr(
        "core.posting_fields.model_client.socket.getaddrinfo",
        _fake_getaddrinfo,
    )

    assert (
        validate_model_base_url("http://localhost:11434/", allow_private_local=True)
        == "http://localhost:11434"
    )
    assert (
        validate_model_base_url("https://openrouter.ai/api/v1", allow_private_local=False)
        == "https://openrouter.ai/api/v1"
    )
    for bad_url in (
        "file:///etc/passwd",
        "http://user:pass@openrouter.ai/api/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://metadata.google.internal./computeMetadata/v1",
        "http://169.254.169.254.nip.io/latest/meta-data",
    ):
        with pytest.raises(InvalidModelBaseUrlError):
            validate_model_base_url(bad_url, allow_private_local=True)

    for remote_blocked_url in (
        "http://127.0.0.1:8080",
        "http://[::ffff:127.0.0.1]:8000",
        "http://db:5432",
        "http://redis:6379",
        "http://localhost.:5432",
        "http://127.0.0.1.nip.io:8000",
    ):
        with pytest.raises(InvalidModelBaseUrlError):
            validate_model_base_url(remote_blocked_url, allow_private_local=False)


@pytest.mark.asyncio
async def test_b9_3_f9_2_f9_3_impersonation_guard_bounded_rerun_all_and_posting_existence(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    _, maker = db_env
    user = await _insert_user(maker, email="guard-target@example.com")
    admin = await _insert_user(maker, email="guard-admin@example.com")

    # Add job_listings table with one real posting (id=10) to test F9-3 existence check.
    async with maker() as s:
        await s.execute(
            text(
                "CREATE TABLE IF NOT EXISTS job_listings ("
                "id INTEGER PRIMARY KEY, role_description TEXT)"
            )
        )
        await s.execute(
            text(
                "INSERT INTO job_listings (id, role_description) "
                "VALUES (10, 'Kestrel Labs hiring Backend Engineer in Berlin.')"
            )
        )
        await s.commit()

    # B9-3 & B9-4: Impersonating admin is rejected with 403 on re-run routes AND POST /discovery/attempts.
    impersonated = SimpleNamespace(
        id=user.id,
        email=user.email,
        is_admin=False,
        is_ultra_admin=False,
        plan="free",
        _real_user=admin,
    )
    async with _api_client(maker, impersonated) as imp_client:
        r_one = await imp_client.post("/posting-fields/10/rerun")
        r_all = await imp_client.post("/posting-fields/rerun-all")
        r_disc = await imp_client.post("/discovery/attempts", json={})
        assert r_one.status_code == 403
        assert r_all.status_code == 403
        assert r_disc.status_code == 403

    # F9-3: Nonexistent posting returns 404 on PATCH and rerun.
    async with _api_client(maker, user) as client:
        missing_patch = await client.patch(
            "/posting-fields/999999", json={"role_title": "Fake"}
        )
        missing_rerun = await client.post(
            "/posting-fields/999999/rerun", json={"posting_text": "Fake"}
        )
        assert missing_patch.status_code == 404
        assert missing_rerun.status_code == 404

    # F9-2: rerun-all respects max_model_tokens and max_postings bounds.
    monkeypatch.setattr(
        "api.routes.posting_fields.resolve_user_model_selection",
        lambda _uid: _LOCAL_MODEL,
    )
    async with maker() as s:
        for pid in (10, 11, 12):
            await apply_user_correction(
                s,
                user_id=user.id,
                posting_id=pid,
                corrections={},
                posting_text=f"Kestrel Labs hiring Role {pid} in Berlin.",
            )
        await s.commit()

    async def _costly_model(
        _sel: UserModelSelection,
        _req: ModelCallRequest,
    ) -> ModelCallResponse:
        return ModelCallResponse(
            fields={"company_title": "Kestrel Labs"},
            evidence={"company_title": "Kestrel Labs"},
            tokens_used=200,
            model_used="llama3.2",
        )

    monkeypatch.setattr("api.routes.posting_fields._model_caller", _costly_model)
    async with _api_client(maker, user) as client:
        bounded = await client.post(
            "/posting-fields/rerun-all",
            json={"max_postings": 3, "max_model_tokens": 150},
        )
        assert bounded.status_code == 200
        bdata = bounded.json()
        assert bdata["processed"] == 1
        assert bdata["unprocessed_limit"] == 2


@pytest.mark.asyncio
async def test_i1_heartbeat_refreshes_during_post_ingest_and_finalize_preserves_reclaimed_attempt(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from core.discovery.models import DiscoveryAttempt

    _, maker = db_env
    user = await _insert_user(maker, email="heartbeat-i1@example.com")

    class _FastAdapter:
        source_name = "remoteok"
        display_label = "Remote OK"

        async def search_jobs(self, **_kw: Any) -> list[dict[str, Any]]:
            return [{"id": 901, "role_description": "Kestrel Labs hiring Staff Engineer."}]

        def parse_job_listing(self, raw: dict[str, Any]) -> Any:
            return SimpleNamespace(**raw)

    # Part A: heartbeats advance while post_ingest_hook is executing.
    async with maker() as s:
        a1, _ = await enqueue_attempt(s, user.id)
        await s.commit()
        a1_id = a1.id

    observed_heartbeats: list[datetime | None] = []

    async def _slow_hook(
        _uid: Any,
        _listings: list[Any],
        _tracker: Any,
        _log: Any,
    ) -> None:
        async with maker() as s:
            row = await s.get(DiscoveryAttempt, a1_id)
            observed_heartbeats.append(row.heartbeat_at if row else None)
        await asyncio.sleep(0.16)
        async with maker() as s:
            row = await s.get(DiscoveryAttempt, a1_id)
            observed_heartbeats.append(row.heartbeat_at if row else None)

    done1 = await execute_attempt(
        maker,
        a1_id,
        adapter_loader=lambda _u: [_FastAdapter()],
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
        post_ingest_hook=_slow_hook,
        stop_poll_interval=0.02,
        heartbeat_interval=0.04,
    )
    assert done1 is not None and done1.phase == AttemptPhase.COMPLETED.value
    assert observed_heartbeats[0] is not None and observed_heartbeats[1] is not None
    assert observed_heartbeats[1] > observed_heartbeats[0]

    # Part B: _finalize_attempt does NOT clobber an attempt already reclaimed as failed.
    async with maker() as s:
        a2, _ = await enqueue_attempt(s, user.id)
        await s.commit()
        a2_id = a2.id

    async def _hook_reclaimed_midflight(
        _uid: Any,
        _listings: list[Any],
        _tracker: Any,
        _log: Any,
    ) -> None:
        async with maker() as s:
            row = await s.get(DiscoveryAttempt, a2_id)
            assert row is not None
            row.phase = AttemptPhase.FAILED.value
            row.outcome_reason = "Reclaimed after lease expiry."
            row.finished_at = datetime.now(UTC)
            await s.commit()

    done2 = await execute_attempt(
        maker,
        a2_id,
        adapter_loader=lambda _u: [_FastAdapter()],
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
        post_ingest_hook=_hook_reclaimed_midflight,
    )
    assert done2 is not None
    assert done2.phase == AttemptPhase.FAILED.value
    assert done2.outcome_reason == "Reclaimed after lease expiry."
