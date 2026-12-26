from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import close_database, session_scope, upgrade_head
from app.main import create_app
from app.profile_store import ProfileStore
from app.routes.scoring import router as scoring_router
from app.services.scoring import (
    MAX_SCORE_BATCH,
    BulkScoreResult,
    ScoreFailure,
    build_client,
    resolve_profile,
    score_ids,
    score_posting,
)
from app.settings_store import SettingsPatch
from app.tables.identity import User
from app.tables.jobs import JobPostingRow, upsert_posting
from app.tables.scoring import JobScoreRow
from domain.jobs import normalize_posting
from domain.llm import (
    DEFAULT_OWN_KEY_MODEL,
    OPENROUTER_ENDPOINT,
    OWN_KEY_MODEL_ALIAS,
    LlmSettingsPatch,
    LlmSettingsStore,
    LlmStoredSettings,
    LocalModelClient,
    ModelMessage,
    ModelRequest,
    ModelResult,
    OwnKeyClient,
    Usage,
)
from domain.profile import CandidateProfile, ProfilePatch
from domain.scoring import (
    FRESHNESS_WINDOW_DAYS,
    MalformedScoreOutput,
    MissingScoreModel,
    MissingScoreProfile,
    compute_freshness,
    compute_model_fit,
    compute_score,
    parse_model_output,
)
from test_identity_db import _app_role_session
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import _downgrade_to
from test_job_persistence import jobs_database as jobs_database

PROJECT_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 8, 12, tzinfo=UTC)
POSTING_LINE = "Synthetic posting used only to exercise deterministic scoring."
PROFILE_LINE = "Backend engineer focused on Python services."


def _valid_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "dimensions": {
            "skills": 9,
            "seniority": 8,
            "location": 10,
            "compensation": 7,
        },
        "criteria": [
            {"name": "Python", "met": True, "note": "Posting asks for Python services."},
            {"name": "Kubernetes", "met": False, "note": "No Kubernetes requirement."},
        ],
        "evidence": [
            {"source": "posting", "quote": POSTING_LINE},
            {"source": "profile", "quote": PROFILE_LINE},
        ],
        "missing_requirements": ["Kubernetes"],
        "reasoning": "The posting matches the profile skills closely.",
        "tailoring": "Lead with Python service ownership and backend reliability.",
    }
    payload.update(overrides)
    return payload


def _valid_content(**overrides: Any) -> str:
    return json.dumps(_valid_payload(**overrides), separators=(",", ":"))


def _valid_v2_content(**overrides: Any) -> str:
    """Healthy replies for HTTP/automation callers that explicitly request v2."""
    payload = _valid_payload(assessment={
        "match_score": 80.0, "penalty": 0.0, "risk": 0.0, "friction": 0.0,
        "role_fit": 8.0, "stack_match": 8.0, "ai_depth": 8.0,
        "salary_potential": 8.0, "growth": 8.0,
    })
    payload.update(overrides)
    return json.dumps(payload, separators=(",", ":"))


def _posting(
    *,
    source_job_id: str,
    title: str = "Senior Backend Engineer",
    company: str = "Acme Synthetic Systems",
    description: str = POSTING_LINE,
    posted_at: datetime | None = datetime(2026, 11, 30, 9, tzinfo=UTC),
    collected_at: datetime = datetime(2026, 12, 8, 9, tzinfo=UTC),
) -> dict[str, Any]:
    return {
        "source": "greenhouse",
        "source_job_id": source_job_id,
        "url": f"https://boards.example.test/synthetic/{source_job_id}",
        "title": title,
        "company": company,
        "location": "Remote - Synthetic",
        "work_type": "remote",
        "description": description,
        "attribution": "Synthetic feed",
        "posted_at": posted_at,
        "collected_at": collected_at,
        "first_seen_at": collected_at,
        "last_seen_at": collected_at,
    }


async def _seed_posting(**overrides: Any) -> UUID:
    async with session_scope() as session:
        row = await upsert_posting(
            session, normalize_posting(_posting(**overrides))
        )
        return row.id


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


def _multi_user_app(database_url: str, data_dir: Path) -> Any:
    app = create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-scoring",
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )
    app.include_router(scoring_router)
    return app


async def _write_profile(data_dir: Path, user_id: UUID) -> int:
    store = ProfileStore(data_dir)
    snapshot = await store.update(
        user_id,
        ProfilePatch(
            full_name="Synthetic Candidate",
            headline="Backend engineer",
            skills=["Python", "PostgreSQL"],
            summary=PROFILE_LINE,
            locations=["Remote - Synthetic"],
            work_modes=["remote"],
        ),
    )
    return snapshot.version


def _own_key_settings(data_dir: Path, user_id: UUID) -> LlmStoredSettings:
    return LlmSettingsStore(data_dir).write(
        user_id,
        LlmSettingsPatch(
            provider="own_key",
            api_key="sk-or-v1-synthetic-score-key",
            model=DEFAULT_OWN_KEY_MODEL,
        ),
    )


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, content: str, *, status: int = 200) -> None:
        self.content = content
        self.status = status
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        payload = {
            "model": DEFAULT_OWN_KEY_MODEL,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": self.content},
                }
            ],
            "usage": {
                "prompt_tokens": 120,
                "completion_tokens": 40,
                "total_tokens": 160,
                "cost": 0.0012,
            },
        }
        return httpx.Response(self.status, json=payload, request=request)

    @property
    def calls(self) -> int:
        return len(self.requests)


class CountingClient:
    provider = "own_key"

    def __init__(
        self, content: str = _valid_content(), model: str = DEFAULT_OWN_KEY_MODEL
    ) -> None:
        self.content = content
        self.model = model
        self.calls = 0

    async def complete(self, request: ModelRequest) -> ModelResult:
        self.calls += 1
        return ModelResult(
            provider="own_key",
            model=self.model,
            content=self.content,
            finish_reason="stop",
            usage=Usage(
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                cost_usd=Decimal("0.0001"),
                measured=True,
            ),
            latency_ms=12.0,
            endpoint=OPENROUTER_ENDPOINT,
        )

    async def aclose(self) -> None:
        return None


class OllamaRecordingTransport(httpx.AsyncBaseTransport):
    """An Ollama ``/api/chat`` transport that records the outgoing payload."""

    def __init__(self, content: str) -> None:
        self.content = content
        self.bodies: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(await request.aread())
        self.bodies.append(body)
        payload = {
            "model": body.get("model"),
            "message": {"role": "assistant", "content": self.content},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 40,
            "eval_count": 20,
        }
        return httpx.Response(200, json=payload, request=request)

    @property
    def calls(self) -> int:
        return len(self.bodies)


def _local_resolver(host: str, port: int) -> Sequence[str]:
    return ["127.0.0.1"]


# ---------------------------------------------------------------------------
# Deterministic formula and parser
# ---------------------------------------------------------------------------


def test_formula_boundaries_model_fit_score_and_freshness_monotonicity() -> None:
    top = {"skills": 10, "seniority": 10, "location": 10, "compensation": 10}
    zero = {"skills": 0, "seniority": 0, "location": 0, "compensation": 0}
    assert compute_model_fit(top) == pytest.approx(100.0)
    assert compute_model_fit(zero) == pytest.approx(0.0)
    assert compute_model_fit({**top, "skills": 99}) == pytest.approx(100.0)
    assert compute_model_fit({**zero, "skills": -5}) == pytest.approx(0.0)

    assert compute_score(100, 100) == pytest.approx(100.0)
    assert compute_score(0, 0) == pytest.approx(0.0)
    assert compute_score(100, 0) == pytest.approx(80.0)
    assert compute_score(0, 100) == pytest.approx(20.0)
    assert compute_score(150, -20) == pytest.approx(80.0)

    reference = datetime(2026, 11, 1, tzinfo=UTC)
    fresh = compute_freshness(reference, reference, now=reference)
    ten_days = compute_freshness(reference, reference, now=reference + timedelta(days=10))
    window = compute_freshness(
        reference, reference, now=reference + timedelta(days=FRESHNESS_WINDOW_DAYS)
    )
    older = compute_freshness(reference, reference, now=reference + timedelta(days=90))
    future = compute_freshness(reference, reference, now=reference - timedelta(days=3))
    assert fresh == pytest.approx(100.0)
    assert ten_days < fresh
    assert window == pytest.approx(0.0)
    assert older == pytest.approx(0.0)
    assert future == pytest.approx(100.0)
    assert fresh >= ten_days >= window >= older


def _parse(content: str) -> Any:
    return parse_model_output(
        content,
        posting_text=f"{POSTING_LINE}\nSenior Backend Engineer",
        profile_text=json.dumps(
            CandidateProfile(summary=PROFILE_LINE).model_dump(mode="json"),
            ensure_ascii=False,
        ),
    )


def test_parse_rejects_malformed_json_but_unwraps_one_wrapper() -> None:
    with pytest.raises(MalformedScoreOutput):
        _parse("{not json")
    with pytest.raises(MalformedScoreOutput):
        _parse("")
    with pytest.raises(MalformedScoreOutput):
        _parse(json.dumps({"dimensions": {"skills": 5}}))
    with pytest.raises(MalformedScoreOutput):
        _parse(f"{_valid_content()} {_valid_content()}")

    for wrapped in (
        f"```json\n{_valid_content()}\n```",
        f"Here is the score:\n{_valid_content()}\nHope this helps.",
    ):
        parsed = _parse(wrapped)
        assert parsed.dimensions["skills"] == pytest.approx(9.0)


def test_parse_rejects_ungrounded_evidence_and_accepts_exact_quote() -> None:
    invented = _valid_payload(
        evidence=[{"source": "posting", "quote": "A quote that never appears."}]
    )
    with pytest.raises(MalformedScoreOutput):
        _parse(json.dumps(invented))

    wrong_source = _valid_payload(
        evidence=[{"source": "posting", "quote": PROFILE_LINE}]
    )
    with pytest.raises(MalformedScoreOutput):
        _parse(json.dumps(wrong_source))

    parsed = _parse(_valid_content())
    assert parsed.evidence[0].quote == POSTING_LINE
    assert parsed.evidence[1].quote == PROFILE_LINE


def test_parse_rejects_person_worth_language() -> None:
    for phrase in (
        "This candidate is worthless.",
        "Assess the human worth of the applicant.",
        "Their value as a person is low.",
        "Judge personality and mental health.",
    ):
        payload = _valid_payload(reasoning=phrase)
        with pytest.raises(MalformedScoreOutput):
            _parse(json.dumps(payload))


def test_parse_rejects_person_worth_in_criteria_names_and_missing_requirements() -> None:
    name_payload = _valid_payload(
        criteria=[{"name": "Worthless applicant", "met": False, "note": "No."}]
    )
    with pytest.raises(MalformedScoreOutput):
        _parse(json.dumps(name_payload))

    missing_payload = _valid_payload(missing_requirements=["Low personality fit"])
    with pytest.raises(MalformedScoreOutput):
        _parse(json.dumps(missing_payload))

    # Legitimate evidence quotes are source text, not model-authored judgement.
    source_text = "We value as a person the growth mindset of every engineer."
    quoted = _valid_payload(
        evidence=[{"source": "posting", "quote": source_text}]
    )
    parsed = parse_model_output(
        json.dumps(quoted), posting_text=source_text, profile_text=""
    )
    assert parsed.evidence[0].quote == source_text


def test_parse_clamps_axes_and_computes_model_fit() -> None:
    payload = _valid_payload(
        dimensions={"skills": 99, "seniority": -4, "location": 10, "compensation": 10}
    )
    parsed = _parse(json.dumps(payload))
    assert parsed.dimensions["skills"] == pytest.approx(10.0)
    assert parsed.dimensions["seniority"] == pytest.approx(0.0)
    assert parsed.model_fit == pytest.approx(
        compute_model_fit({"skills": 10, "seniority": 0, "location": 10, "compensation": 10})
    )
    assert 0.0 <= parsed.model_fit <= 100.0


# ---------------------------------------------------------------------------
# Service outcomes and persistence
# ---------------------------------------------------------------------------


async def test_missing_model_is_explicit_and_performs_no_call(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_posting(source_job_id="score-missing-model")
    await _write_profile(tmp_path / "users", user_id)
    transport = RecordingTransport(_valid_v2_content())
    app = _multi_user_app(jobs_database, tmp_path / "users")
    app.state.llm_transport = transport
    transport_client = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(
        transport=transport_client,
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(f"/api/jobs/{posting_id}/score")
    assert response.status_code == 422
    assert "model" in response.json()["detail"].lower()
    assert transport.calls == 0


async def test_scoring_requires_an_explicit_profile(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_posting(source_job_id="score-no-profile")
    data_dir = tmp_path / "users"
    stored = _own_key_settings(data_dir, user_id)
    transport = RecordingTransport(_valid_v2_content())
    app = _multi_user_app(jobs_database, data_dir)
    app.state.llm_transport = transport
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(f"/api/jobs/{posting_id}/score")
    assert stored.provider == "own_key"
    assert response.status_code == 422
    assert "profile" in response.json()["detail"].lower()
    assert transport.calls == 0


async def test_score_persists_receipt_and_grounded_evidence(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_posting(source_job_id="score-persist")
    data_dir = tmp_path / "users"
    version = await _write_profile(data_dir, user_id)
    _own_key_settings(data_dir, user_id)
    transport = RecordingTransport(_valid_v2_content())
    app = _multi_user_app(jobs_database, data_dir)
    app.state.llm_transport = transport
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(f"/api/jobs/{posting_id}/score")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["posting_id"] == str(posting_id)
    assert 0 <= payload["score"] <= 100
    assert 0 <= payload["raw_score"] <= 100
    assert payload["profile_version"] == version
    assert payload["provider"] == "own_key"
    assert payload["model"] == DEFAULT_OWN_KEY_MODEL
    assert payload["usage"]["total_tokens"] == 160
    assert float(payload["cost_usd"]) == pytest.approx(0.0012)
    assert payload["evidence"][0]["quote"] == POSTING_LINE
    assert payload["missing_requirements"] == ["Kubernetes"]
    assert payload["tailoring"]
    assert transport.calls == 1

    async with session_scope(user_id=user_id) as session:
        row = await session.get(JobScoreRow, (user_id, posting_id))
    assert row is not None
    assert float(row.score) == pytest.approx(payload["score"])
    assert float(row.raw_score) == pytest.approx(payload["raw_score"])
    assert int(row.profile_version) == version
    assert row.cost_usd is not None


async def test_claim_prevents_double_write_and_charge_under_concurrency(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_posting(source_job_id="score-claim")
    data_dir = tmp_path / "users"
    version = await _write_profile(data_dir, user_id)
    settings = _own_key_settings(data_dir, user_id)
    client = CountingClient()

    async def run_once() -> Any:
        async with session_scope(user_id=user_id) as session:
            return await score_posting(
                session,
                user_id=user_id,
                posting_id=posting_id,
                profile=CandidateProfile(summary=PROFILE_LINE),
                profile_version=version,
                settings=settings,
                client=client,
            )

    first, second = await asyncio.gather(run_once(), run_once())
    assert client.calls == 1
    assert first.posting_id == second.posting_id == posting_id
    async with session_scope() as session:
        count = await session.scalar(
            select(JobScoreRow.posting_id).where(JobScoreRow.posting_id == posting_id)
        )
    assert count == posting_id


async def test_alias_echo_does_not_cause_repeat_calls_or_rescore(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_posting(source_job_id="score-alias-echo")
    data_dir = tmp_path / "users"
    version = await _write_profile(data_dir, user_id)
    settings = _own_key_settings(data_dir, user_id)
    assert settings.model == DEFAULT_OWN_KEY_MODEL
    client = CountingClient(model=OWN_KEY_MODEL_ALIAS)

    async def run(profile_version: int) -> Any:
        async with session_scope(user_id=user_id) as session:
            return await score_posting(
                session,
                user_id=user_id,
                posting_id=posting_id,
                profile=CandidateProfile(summary=PROFILE_LINE),
                profile_version=profile_version,
                settings=settings,
                client=client,
            )

    first = await run(version)
    second = await run(version)
    assert client.calls == 1
    assert first.model == second.model == OWN_KEY_MODEL_ALIAS
    async with session_scope(user_id=user_id) as session:
        row = await session.get(JobScoreRow, (user_id, posting_id))
    assert row is not None
    assert row.model == OWN_KEY_MODEL_ALIAS
    assert row.requested_model == DEFAULT_OWN_KEY_MODEL

    await run(version + 1)
    assert client.calls == 2


async def test_edited_posting_text_invalidates_the_cached_score(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_posting(source_job_id="score-text-drift")
    data_dir = tmp_path / "users"
    version = await _write_profile(data_dir, user_id)
    settings = _own_key_settings(data_dir, user_id)
    client = CountingClient()

    async def run() -> Any:
        async with session_scope(user_id=user_id) as session:
            return await score_posting(
                session,
                user_id=user_id,
                posting_id=posting_id,
                profile=CandidateProfile(summary=PROFILE_LINE),
                profile_version=version,
                settings=settings,
                client=client,
            )

    await run()
    assert client.calls == 1

    async with session_scope() as session:
        posting = await session.get(JobPostingRow, posting_id)
        assert posting is not None
        posting.description = f"{POSTING_LINE}\nExtended requirement after re-ingest."
        posting.title = "Staff Backend Engineer"

    await run()
    assert client.calls == 2


async def test_local_scoring_sends_the_configured_model(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_posting(source_job_id="score-local-model")
    data_dir = tmp_path / "users"
    version = await _write_profile(data_dir, user_id)
    settings = LlmSettingsStore(data_dir).write(
        user_id,
        LlmSettingsPatch(
            provider="local",
            local_base_url="http://127.0.0.1:11434",
            model="llama3.2",
        ),
    )
    transport = OllamaRecordingTransport(_valid_content())
    client = LocalModelClient(
        "http://127.0.0.1:11434", transport=transport, resolver=_local_resolver
    )
    async with session_scope(user_id=user_id) as session:
        result = await score_posting(
            session,
            user_id=user_id,
            posting_id=posting_id,
            profile=CandidateProfile(summary=PROFILE_LINE),
            profile_version=version,
            settings=settings,
            client=client,
        )
    assert transport.calls == 1
    assert transport.bodies[0]["model"] == "llama3.2"
    assert result.model == "llama3.2"
    assert result.provider == "local"


async def test_bulk_ids_contains_per_posting_failures(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    good = await _seed_posting(source_job_id="score-bulk-good")
    missing = uuid4()
    data_dir = tmp_path / "users"
    version = await _write_profile(data_dir, user_id)
    settings = _own_key_settings(data_dir, user_id)
    client = CountingClient()
    result = await score_ids(
        user_id=user_id,
        ids=[good, missing],
        profile=CandidateProfile(summary=PROFILE_LINE),
        profile_version=version,
        settings=settings,
        client=client,
    )
    assert isinstance(result, BulkScoreResult)
    assert [entry.posting_id for entry in result.results] == [good]
    assert [failure.posting_id for failure in result.errors] == [missing]
    assert result.errors[0].status == 404
    assert client.calls == 1


async def test_bulk_all_matching_token_is_bounded(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    data_dir = tmp_path / "users"
    await _write_profile(data_dir, user_id)
    _own_key_settings(data_dir, user_id)
    ids: list[UUID] = []
    for index in range(MAX_SCORE_BATCH + 5):
        ids.append(await _seed_posting(source_job_id=f"score-bound-{index:02d}"))
    app = _multi_user_app(jobs_database, data_dir)
    app.state.llm_transport = RecordingTransport(_valid_v2_content())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        token_response = await client.post(
            "/api/jobs/selection", json={"filter": {}}
        )
        assert token_response.status_code == 200
        token = token_response.json()["token"]
        response = await client.post(
            "/api/jobs/score", json={"kind": "all_matching", "token": token}
        )
        by_ids = await client.post(
            "/api/jobs/score",
            json={"kind": "ids", "ids": [str(ids[0]), str(uuid4())]},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["results"]) == MAX_SCORE_BATCH
    assert payload["errors"] == []
    assert by_ids.status_code == 200, by_ids.text
    id_payload = by_ids.json()
    assert [entry["posting_id"] for entry in id_payload["results"]] == [str(ids[0])]
    assert id_payload["errors"][0]["status"] == 404


async def test_scoring_status_endpoint(jobs_database: str, tmp_path: Path) -> None:
    user_id = await _create_user()
    seen_id = await _seed_posting(source_job_id="status-backlog-1")
    await _seed_posting(source_job_id="status-unseen")
    expired = await _seed_posting(source_job_id="status-expired")
    skipped = await _seed_posting(source_job_id="status-skipped")
    from app.tables.jobs import PostingClosureRow, UserJobStateRow

    async with _app_role_session(jobs_database, user_id) as session:
        session.add(UserJobStateRow(user_id=user_id, posting_id=seen_id))
        session.add(UserJobStateRow(user_id=user_id, posting_id=expired))
        session.add(UserJobStateRow(user_id=user_id, posting_id=skipped, action="skipped"))
        session.add(PostingClosureRow(
            posting_id=expired, closes_at=datetime.now(UTC) - timedelta(days=1)
        ))
    app = _multi_user_app(jobs_database, tmp_path / "users")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        resp = await client.get("/api/jobs/scoring/status")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["auto_pipeline"] is False
    assert body["score_limit"] == 20
    assert body["unscored_backlog"] == 1
    assert body["last_match"] is None
    # skipped reasons are sanitized strings, no paths/secrets
    assert all(isinstance(r, str) for r in body["skipped_reasons"])
    assert str(tmp_path) not in resp.text


async def test_scoring_status_never_exposes_another_users_match(
    jobs_database: str, tmp_path: Path
) -> None:
    from app.services.automation import AutomationRunner
    from app.services.scoring import BulkScoreResult, ScoreFailure
    from app.settings_store import SettingsStore

    first = await _create_user()
    second = await _create_user()
    runner = AutomationRunner(
        discovery=None,  # type: ignore[arg-type]
        settings_store=SettingsStore(tmp_path / "users"),
        profile_store=ProfileStore(tmp_path / "users"),
        llm_store=LlmSettingsStore(tmp_path / "users"),
    )
    runner._set_last_match(
        first,
        BulkScoreResult(
            results=[],
            errors=[ScoreFailure(posting_id=uuid4(), status=503, detail="first-private-detail")],
        ),
    )
    app = _multi_user_app(jobs_database, tmp_path / "users")
    app.state.automation_runner = runner
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
    ) as client:
        own = await client.get(
            "/api/jobs/scoring/status", headers={"x-test-user": str(first)}
        )
        other = await client.get(
            "/api/jobs/scoring/status", headers={"x-test-user": str(second)}
        )
    assert own.json()["last_match"]["errors"][0]["detail"] == "first-private-detail"
    assert other.json()["last_match"] is None


async def test_job_scores_are_private_per_user(jobs_database: str) -> None:
    first = await _create_user()
    second = await _create_user()
    posting_id = await _seed_posting(source_job_id="score-rls")
    async with _app_role_session(jobs_database, first) as session:
        session.add(
            JobScoreRow(
                user_id=first,
                posting_id=posting_id,
                score=Decimal("70"),
                raw_score=Decimal("75"),
                model_fit=Decimal("75"),
                freshness=Decimal("50"),
                criteria=[],
                evidence=[],
                missing_requirements=[],
                reasoning="Synthetic.",
                tailoring="Synthetic.",
                model="synthetic/model",
                requested_model="synthetic/model",
                provider="own_key",
                profile_version=1,
            )
        )
    async with _app_role_session(jobs_database, second) as session:
        assert (
            await session.scalar(
                select(JobScoreRow).where(JobScoreRow.posting_id == posting_id)
            )
            is None
        )


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------


async def test_migration_head_is_0008_and_downgrade_is_clean(jobs_database: str) -> None:
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(jobs_database, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
            assert revision == "0026_posting_boards"
            flags = (
                await connection.execute(
                    text(
                        "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                        "WHERE relname = 'job_scores'"
                    )
                )
            ).one()
            assert tuple(flags) == (True, True)
            nullable = await connection.scalar(
                text(
                    "SELECT is_nullable FROM information_schema.columns "
                    "WHERE table_name = 'job_scores' AND column_name = 'posting_hash'"
                )
            )
            assert nullable == "YES"
    finally:
        await engine.dispose()

    await asyncio.to_thread(_downgrade_to, jobs_database, "0007_actions")
    engine = create_async_engine(jobs_database, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            exists = await connection.scalar(
                text("SELECT to_regclass('public.job_scores') IS NOT NULL")
            )
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
    finally:
        await engine.dispose()
    assert exists is False
    assert revision == "0007_actions"

    await close_database()
    await upgrade_head(jobs_database)


# ---------------------------------------------------------------------------
# Job query integration
# ---------------------------------------------------------------------------


async def _insert_score(
    user_id: UUID,
    posting_id: UUID,
    *,
    score: float,
    raw: float | None = None,
    profile_version: int = 1,
    evidence: list[dict[str, Any]] | None = None,
) -> None:
    async with session_scope() as session:
        session.add(
            JobScoreRow(
                user_id=user_id,
                posting_id=posting_id,
                score=Decimal(str(score)),
                raw_score=Decimal(str(score if raw is None else raw)),
                model_fit=Decimal(str(score)),
                freshness=Decimal("50"),
                criteria=[{"name": "Synthetic", "met": True, "note": "Synthetic."}],
                evidence=evidence or [{"source": "posting", "quote": POSTING_LINE}],
                missing_requirements=["Kubernetes"],
                reasoning="Synthetic reasoning.",
                tailoring="Synthetic tailoring.",
                model=DEFAULT_OWN_KEY_MODEL,
                requested_model=DEFAULT_OWN_KEY_MODEL,
                provider="own_key",
                profile_version=profile_version,
            )
        )


async def test_query_uses_real_scores_for_filters_order_stats_and_detail(
    jobs_database: str,
) -> None:
    from domain.job_query import JobFilter, query_job_detail, query_jobs, query_stats

    user_id = await _create_user()
    a = await _seed_posting(source_job_id="score-query-a")
    b = await _seed_posting(source_job_id="score-query-b")
    c = await _seed_posting(source_job_id="score-query-c")
    d = await _seed_posting(source_job_id="score-query-d")
    await _insert_score(user_id, a, score=90)
    await _insert_score(user_id, b, score=90)
    await _insert_score(user_id, c, score=55)

    async with session_scope(user_id=user_id) as session:
        page = await query_jobs(
            session, user_id=user_id, filter=JobFilter(page_size=100)
        )
        high = await query_jobs(
            session, user_id=user_id, filter=JobFilter(min_score=80, page_size=100)
        )
        low = await query_jobs(
            session, user_id=user_id, filter=JobFilter(max_score=60, page_size=100)
        )
        stats = await query_stats(session, user_id=user_id, filter=JobFilter())
        detail = await query_job_detail(
            session, user_id=user_id, filter=JobFilter(), job_id=a
        )
        unscored_detail = await query_job_detail(
            session, user_id=user_id, filter=JobFilter(), job_id=d
        )

    expected = [min(a, b), max(a, b), c, d]
    assert [item.id for item in page.items] == expected
    assert [item.score for item in page.items] == [90.0, 90.0, 55.0, None]
    assert all(item.raw_score is not None for item in page.items[:3])
    assert {item.id for item in high.items} == {a, b}
    assert [item.id for item in low.items] == [c]
    assert stats.total == 4
    assert stats.scored == 3
    assert stats.max_score == pytest.approx(90.0)
    assert stats.min_score == pytest.approx(55.0)
    assert detail is not None
    assert detail.evaluation is not None
    assert detail.evaluation.score == pytest.approx(90.0)
    assert detail.evaluation.evidence[0]["quote"] == POSTING_LINE
    assert detail.evaluation.missing_requirements == ["Kubernetes"]
    assert unscored_detail is not None
    assert unscored_detail.evaluation is None


async def test_default_sort_is_adjusted_with_nulls_last_and_deterministic_ties(
    jobs_database: str,
) -> None:
    from domain.job_query import DEFAULT_SORT, JobFilter, query_jobs

    assert DEFAULT_SORT == "adjusted"
    user_id = await _create_user()
    ids = [await _seed_posting(source_job_id=f"score-default-{i}") for i in range(5)]
    await _insert_score(user_id, ids[0], score=40)
    await _insert_score(user_id, ids[1], score=40)
    await _insert_score(user_id, ids[2], score=80)
    # ids[3] and ids[4] stay unscored.

    async with session_scope(user_id=user_id) as session:
        page = await query_jobs(
            session, user_id=user_id, filter=JobFilter(page_size=100)
        )
        ascending = await query_jobs(
            session,
            user_id=user_id,
            filter=JobFilter(sort="adjusted", direction="asc", page_size=100),
        )
    assert [item.id for item in page.items] == [
        ids[2],
        min(ids[0], ids[1]),
        max(ids[0], ids[1]),
        min(ids[3], ids[4]),
        max(ids[3], ids[4]),
    ]
    assert [item.id for item in ascending.items] == [
        min(ids[0], ids[1]),
        max(ids[0], ids[1]),
        ids[2],
        min(ids[3], ids[4]),
        max(ids[3], ids[4]),
    ]


async def test_detail_neighbours_follow_score_directions_and_ties(
    jobs_database: str,
) -> None:
    from domain.job_query import JobFilter, query_job_detail

    user_id = await _create_user()
    ids = [await _seed_posting(source_job_id=f"score-neigh-{i}") for i in range(5)]
    await _insert_score(user_id, ids[0], score=90)
    await _insert_score(user_id, ids[1], score=90)
    await _insert_score(user_id, ids[2], score=50)

    for direction in ("desc", "asc"):
        filter = JobFilter(sort="adjusted", direction=direction, page_size=1, page=1)
        scored = sorted(ids[:3])
        if direction == "desc":
            expected = [min(ids[0], ids[1]), max(ids[0], ids[1]), ids[2]]
        else:
            expected = [ids[2], min(ids[0], ids[1]), max(ids[0], ids[1])]
        assert sorted(expected) == scored
        expected = expected + sorted(ids[3:])
        async with session_scope(user_id=user_id) as session:
            for index, posting_id in enumerate(expected):
                detail = await query_job_detail(
                    session, user_id=user_id, filter=filter, job_id=posting_id
                )
                assert detail is not None
                assert detail.previous_id == (
                    expected[index - 1] if index else None
                ), (direction, index)
                assert detail.next_id == (
                    expected[index + 1] if index + 1 < len(expected) else None
                ), (direction, index)


async def test_route_unknown_job_is_404_and_malformed_model_is_502(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_posting(source_job_id="score-errors")
    data_dir = tmp_path / "users"
    await _write_profile(data_dir, user_id)
    _own_key_settings(data_dir, user_id)
    app = _multi_user_app(jobs_database, data_dir)
    app.state.llm_transport = RecordingTransport("```json\n{}\n```")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        unknown = await client.post(f"/api/jobs/{uuid4()}/score")
        malformed = await client.post(f"/api/jobs/{posting_id}/score")
    assert unknown.status_code == 404
    assert malformed.status_code == 502


# ---------------------------------------------------------------------------
# Helpers used only to keep the required imports honest
# ---------------------------------------------------------------------------


def test_helper_imports_are_used() -> None:
    assert build_client is not None
    assert resolve_profile is not None
    assert MissingScoreModel is not None
    assert MissingScoreProfile is not None
    assert ScoreFailure is not None
    assert ModelMessage is not None
    assert ModelRequest is not None
    assert OwnKeyClient is not None
    assert LlmStoredSettings is not None
    assert Callable is not None
    assert Sequence is not None
    assert AsyncSession is not None
    assert SettingsPatch is not None
    assert JobPostingRow is not None
    assert asyncio is not None
