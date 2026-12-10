"""End-to-end v2 scoring integration (synthetic/fake only, no provider calls).

Covers: v2 request -> persistence -> result with real posting age, v1 cache /
version separation, additive migration 0015 upgrade/downgrade, prompt contract
(full nine-field ``assessment``, no in-assessment defaults) and the "no
evidence -> no fabricated score" path. DB-backed tests reuse the ``jobs_database``
fixture chain from ``tests/test_scoring.py`` (throwaway Postgres container).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.db import session_scope, upgrade_head
from app.services.scoring import score_posting
from app.tables.scoring import JobScoreRow
from domain.job_query import JobFilter, query_job_detail
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from domain.profile import CandidateProfile
from domain.scoring import (
    posting_text,
    profile_text,
)
from domain.scoring_v2 import compute_v2_score
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import (
    _downgrade_to,
)
from test_job_persistence import (
    jobs_database as jobs_database,
)
from test_scoring import (
    POSTING_LINE,
    PROFILE_LINE,
    CountingClient,
    _create_user,
    _seed_posting,
    _valid_payload,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# A posting posted 2026-11-08, collected 2026-11-30: age = 22 days at the
# collected moment -> v2 age multiplier exactly 0.5 (grace 7, decay over 30).
FRESH_POSTED = datetime(2026, 11, 8, 9, tzinfo=None)
FRESH_COLLECTED = datetime(2026, 11, 30, 9, tzinfo=None)


def _fresh_assessment(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "match_score": 80.0,
        "penalty": 0.0,
        "risk": 0.0,
        "friction": 0.0,
        "role_fit": 8.0,
        "stack_match": 8.0,
        "ai_depth": 8.0,
        "salary_potential": 8.0,
        "growth": 8.0,
    }
    data.update(overrides)
    return data


def _v2_payload(**overrides: Any) -> dict[str, Any]:
    payload = _valid_payload(assessment=_fresh_assessment())
    payload.update(overrides)
    return payload


def _v2_content(**overrides: Any) -> str:
    return json.dumps(_v2_payload(**overrides), separators=(",", ":"))


def _own_key_settings(data_dir: Path, user_id: UUID) -> Any:
    return LlmSettingsStore(data_dir).write(
        user_id,
        LlmSettingsPatch(
            provider="own_key",
            api_key="sk-or-v1-synthetic-score-key",
        ),
    )


class CustomProviderCountingClient(CountingClient):
    """Fake client whose receipt carries a >16-char custom provider ID."""

    def __init__(
        self,
        content: str,
        *,
        provider: str = "openai_compatible",
        model: str = "custom-model-1",
    ) -> None:
        super().__init__(content=content, model=model)
        self._provider = provider

    async def complete(self, request: Any) -> Any:
        self.calls += 1
        from decimal import Decimal

        from domain.llm import ModelResult, Usage

        return ModelResult(
            provider=self._provider,  # type: ignore[arg-type]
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
            endpoint="https://api.example.com/v1/chat/completions",
        )


def _fresh_profile() -> CandidateProfile:
    return CandidateProfile(summary=PROFILE_LINE)


async def _seed_fresh_posting(source_job_id: str) -> UUID:
    """Seed a posting with known posted/collected dates straddling the decay."""

    from datetime import UTC

    return await _seed_posting(
        source_job_id=source_job_id,
        posted_at=FRESH_POSTED.replace(tzinfo=UTC),
        collected_at=FRESH_COLLECTED.replace(tzinfo=UTC),
    )


async def _score(
    user_id: UUID,
    posting_id: UUID,
    settings: Any,
    client: CountingClient,
    *,
    formula_version: int = 2,
) -> Any:
    from datetime import UTC

    async with session_scope(user_id=user_id) as session:
        return await score_posting(
            session,
            user_id=user_id,
            posting_id=posting_id,
            profile=_fresh_profile(),
            profile_version=1,
            settings=settings,
            client=client,
            formula_version=formula_version,
            now=datetime(2026, 11, 30, 21, tzinfo=UTC),
        )


async def _row(user_id: UUID, posting_id: UUID) -> JobScoreRow | None:
    async with session_scope(user_id=user_id) as session:
        return await session.get(JobScoreRow, (user_id, posting_id))


# ---------------------------------------------------------------------------
# v2 request -> result (real posting age, not a default)
# ---------------------------------------------------------------------------


async def test_v2_score_uses_real_posting_age(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_fresh_posting("v2-age-decay")
    settings = _own_key_settings(tmp_path / "users", user_id)
    client = CountingClient(content=_v2_content())

    result = await _score(user_id, posting_id, settings, client)
    assert client.calls == 1

    # age = 2026-11-30 21:00 - 2026-11-08 09:00 = 22.5 days -> multiplier 0.4833...
    # base = 0.55*80 + 0.45*(40/50)*100 = 80; haircut = 1; final = 80 * age_mult.
    expected = compute_v2_score(_fresh_assessment(), age_days=22.5)
    assert result.formula_version == 2
    assert result.score == pytest.approx(expected.final_score)
    assert result.raw_score == pytest.approx(80.0)
    assert result.model_fit == pytest.approx(80.0)
    assert result.assessment == pytest.approx(_fresh_assessment())
    assert result.tier == expected.tier
    assert result.recommendation == expected.recommendation
    assert result.age_multiplier == pytest.approx(expected.age_multiplier)
    assert result.haircut_multiplier == pytest.approx(1.0)
    # Posting date is inside the v1 freshness window, so freshness is stored
    # too (v2 does not reuse it), but the final score ignores it.
    assert 0.0 < result.freshness < 100.0

    row = await _row(user_id, posting_id)
    assert row is not None
    assert int(row.formula_version) == 2
    assert row.assessment == pytest.approx(_fresh_assessment())
    assert float(row.score) == pytest.approx(result.score)
    assert float(row.raw_score) == pytest.approx(80.0)
    assert float(row.model_fit) == pytest.approx(80.0)
    assert float(row.haircut_multiplier) == pytest.approx(1.0)
    assert float(row.age_multiplier) == pytest.approx(expected.age_multiplier)
    assert row.tier == expected.tier
    assert row.recommendation == expected.recommendation

    async with session_scope(user_id=user_id) as session:
        detail = await query_job_detail(
            session, user_id=user_id, filter=JobFilter(), job_id=posting_id
        )
    assert detail is not None and detail.evaluation is not None
    saved = detail.evaluation
    assert saved.formula_version == 2
    assert saved.score == pytest.approx(result.score)
    assert saved.assessment == pytest.approx(_fresh_assessment())
    assert saved.haircut_multiplier == pytest.approx(1.0)
    assert saved.age_multiplier == pytest.approx(expected.age_multiplier)
    assert saved.tier == expected.tier
    assert saved.recommendation == expected.recommendation


@pytest.mark.parametrize(
    "provider", ["openai_compatible", "anthropic_compatible"]
)
async def test_custom_provider_score_persists_long_provider_id(
    jobs_database: str, tmp_path: Path, provider: str
) -> None:
    """A >16-char custom provider ID fits the widened ``provider`` column.

    ``openai_compatible`` is 17 chars and ``anthropic_compatible`` is 20;
    the old ``varchar(16)`` truncated/failed on them. Scoring with a fake
    client (no live network) must persist and read back the exact provider
    and ``formula_version``.
    """

    user_id = await _create_user()
    posting_id = await _seed_fresh_posting(f"custom-{provider}")
    settings = LlmSettingsStore(tmp_path / "users").write(
        user_id,
        LlmSettingsPatch(
            provider=provider,  # type: ignore[arg-type]
            model="custom-model-1",
            custom_base_url="https://api.example.com/v1",
            api_key="sk-synthetic-custom-key",
        ),
    )
    client = CustomProviderCountingClient(content=_v2_content(), provider=provider)

    result = await _score(user_id, posting_id, settings, client)
    assert client.calls == 1
    assert result.provider == provider
    assert result.formula_version == 2
    assert len(result.provider) > 16

    row = await _row(user_id, posting_id)
    assert row is not None
    assert row.provider == provider
    assert int(row.formula_version) == 2


async def test_v2_haircut_components_lower_final_score(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_fresh_posting("v2-haircut")
    settings = _own_key_settings(tmp_path / "users", user_id)
    client = CountingClient(
        content=_v2_content(assessment=_fresh_assessment(penalty=100))
    )

    result = await _score(user_id, posting_id, settings, client)
    expected = compute_v2_score(_fresh_assessment(penalty=100), age_days=22.5)
    assert result.formula_version == 2
    assert result.haircut_multiplier == pytest.approx(0.75)
    assert result.score == pytest.approx(expected.final_score)
    assert result.raw_score == pytest.approx(80.0)


# ---------------------------------------------------------------------------
# v1 cache / version separation: no reinterpretation, no cross-version reuse
# ---------------------------------------------------------------------------


async def test_v1_row_not_reused_for_v2_request(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_fresh_posting("v1-then-v2")
    settings = _own_key_settings(tmp_path / "users", user_id)

    v1_client = CountingClient(content=json.dumps(_valid_payload()))
    v1 = await _score(user_id, posting_id, settings, v1_client, formula_version=1)
    assert v1.formula_version == 1
    assert v1.tier is None
    assert v1.recommendation is None
    assert v1.assessment == {}
    assert v1.age_multiplier is None
    v1_score = v1.score

    v2_client = CountingClient(content=_v2_content())
    v2 = await _score(user_id, posting_id, settings, v2_client, formula_version=2)
    assert v2_client.calls == 1  # v1 row must not satisfy the v2 request
    assert v2.formula_version == 2
    row = await _row(user_id, posting_id)
    assert row is not None
    assert int(row.formula_version) == 2
    assert row.tier is not None
    assert v2.score != pytest.approx(v1_score)  # v2 final replaces the v1 score


async def test_v2_row_not_reused_for_v1_request(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_fresh_posting("v2-then-v1")
    settings = _own_key_settings(tmp_path / "users", user_id)

    v2_client = CountingClient(content=_v2_content())
    v2 = await _score(user_id, posting_id, settings, v2_client, formula_version=2)
    assert v2.formula_version == 2

    v1_client = CountingClient(content=json.dumps(_valid_payload()))
    v1 = await _score(user_id, posting_id, settings, v1_client, formula_version=1)
    assert v1_client.calls == 1  # v2 row must not satisfy the v1 request
    assert v1.formula_version == 1
    assert v1.tier is None
    row = await _row(user_id, posting_id)
    assert row is not None
    assert int(row.formula_version) == 1
    async with session_scope(user_id=user_id) as session:
        detail = await query_job_detail(
            session, user_id=user_id, filter=JobFilter(), job_id=posting_id
        )
    assert detail is not None and detail.evaluation is not None
    assert detail.evaluation.formula_version == 1
    assert detail.evaluation.assessment == {}
    assert detail.evaluation.score == pytest.approx(v1.score)
    assert row.tier is None
    assert row.recommendation is None
    assert row.assessment == {}


async def test_v1_cache_still_hits_within_v1(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_fresh_posting("v1-cache-hit")
    settings = _own_key_settings(tmp_path / "users", user_id)
    client = CountingClient(content=json.dumps(_valid_payload()))

    first = await _score(user_id, posting_id, settings, client, formula_version=1)
    second = await _score(user_id, posting_id, settings, client, formula_version=1)
    assert client.calls == 1
    assert first.score == pytest.approx(second.score)
    assert second.formula_version == 1


# ---------------------------------------------------------------------------
# No fabricated score on missing evidence
# ---------------------------------------------------------------------------


async def test_v2_missing_evidence_is_not_scored(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_fresh_posting("v2-no-evidence")
    settings = _own_key_settings(tmp_path / "users", user_id)
    bad = _v2_payload(evidence=[{"source": "posting", "quote": "a quote that never appears"}])
    client = CountingClient(content=json.dumps(bad))

    from domain.scoring import MalformedScoreOutput

    with pytest.raises(MalformedScoreOutput):
        await _score(user_id, posting_id, settings, client)
    assert client.calls == 1
    assert await _row(user_id, posting_id) is None


# ---------------------------------------------------------------------------
# Migration 0015: additive, reversible, v1 rows untouched
# ---------------------------------------------------------------------------


async def test_migration_0015_additive_upgrade_downgrade(
    jobs_database: str,
) -> None:
    url = jobs_database
    await asyncio.to_thread(_downgrade_to, url, "0014_billing")

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            revision = await connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )
            assert revision == "0014_billing"
            columns = {
                row[0]
                for row in (
                    await connection.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name='job_scores'"
                        )
                    )
                ).all()
            }
            assert "formula_version" not in columns
    finally:
        await engine.dispose()

    await upgrade_head(url)

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            revision = await connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )
            assert revision == "0023_posting_observations"
            info = {
                row[0]: (row[1], row[2])
                for row in (
                    await connection.execute(
                        text(
                            "SELECT column_name, data_type, is_nullable "
                            "FROM information_schema.columns "
                            "WHERE table_name='job_scores'"
                        )
                    )
                ).all()
            }
            assert info["formula_version"][1] == "NO"
            assert info["assessment"][0] == "jsonb"
            assert info["haircut_multiplier"][0] == "numeric"
            assert info["age_multiplier"][0] == "numeric"
            assert info["tier"][1] == "YES"
            assert info["recommendation"][1] == "YES"
    finally:
        await engine.dispose()

    # Existing/system rows survive: downgrade + re-upgrade is clean.
    await asyncio.to_thread(_downgrade_to, url, "0014_billing")
    await upgrade_head(url)
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            revision = await connection.scalar(
                text("SELECT version_num FROM alembic_version")
            )
            assert revision == "0023_posting_observations"
    finally:
        await engine.dispose()


async def test_v1_row_defaults_after_0015_keep_null_tier(
    jobs_database: str,
) -> None:
    """A v1 row written before 0015 keeps NULL tier/recommendation after upgrade."""

    url = jobs_database
    user_id = await _create_user()
    posting_id = await _seed_fresh_posting("pre-0015-v1-row")
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO job_scores (user_id, posting_id, score, raw_score,"
                    " model_fit, freshness, reasoning, tailoring, model,"
                    " requested_model, provider, profile_version)"
                    " VALUES (:u, :p, 70, 60, 60, 50, 'r', 't', 'm', 'm', 'own_key', 1)"
                ),
                {"u": str(user_id), "p": str(posting_id)},
            )
        await asyncio.to_thread(_downgrade_to, url, "0014_billing")
        await upgrade_head(url)
        async with engine.begin() as connection:
            row = (
                await connection.execute(
                    text(
                        "SELECT formula_version, assessment, haircut_multiplier,"
                        " age_multiplier, tier, recommendation, score"
                        " FROM job_scores WHERE user_id=:u AND posting_id=:p"
                    ),
                    {"u": str(user_id), "p": str(posting_id)},
                )
            ).one()
            assert row[0] == 1
            assert row[1] == {}
            assert row[2] is None and row[3] is None
            assert row[4] is None and row[5] is None
            assert float(row[6]) == pytest.approx(70.0)
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Prompt contract: full assessment, exact 9 fields, no in-assessment defaults
# ---------------------------------------------------------------------------


def test_prompt_requests_full_assessment_with_exact_nine_fields() -> None:
    from domain.scoring import SYSTEM_PROMPT

    expected = (
        "match_score",
        "penalty",
        "risk",
        "friction",
        "role_fit",
        "stack_match",
        "ai_depth",
        "salary_potential",
        "growth",
    )
    for field in expected:
        assert f'"{field}"' in SYSTEM_PROMPT
    # Ranges stated: 0..100 for match/negative inputs, 0..10 for the five axes.
    for token in ("0-100", "0-10"):
        assert token in SYSTEM_PROMPT
    # No defaults inside the assessment shape (the parser refuses them anyway).
    assert '"assessment"' in SYSTEM_PROMPT
    assert '"assessment": {' in SYSTEM_PROMPT
    assessment_block = SYSTEM_PROMPT.split('"assessment": {', 1)[1].split("},", 1)[0]
    assert "default" not in assessment_block.lower()
    for field in expected:
        assert f'"{field}"' in assessment_block
    # Grounding / person-worth safety stays in the prompt.
    assert "verbatim" in SYSTEM_PROMPT
    assert "worth" in SYSTEM_PROMPT


def test_age_days_uses_posted_at_then_collected_at() -> None:
    """posted_at wins; collected_at is the fallback; result is days at `now`."""

    from app.services.scoring import _age_days

    posted = datetime(2026, 11, 8, 9, tzinfo=None)
    collected = datetime(2026, 11, 20, 9, tzinfo=None)
    now = datetime(2026, 11, 30, 21, tzinfo=None)
    assert _age_days(posted, collected, now=now) == pytest.approx(22.5)
    assert _age_days(None, collected, now=now) == pytest.approx(10.5)
    # Future-dated postings keep the v2 behavior (age <= 7 -> full multiplier);
    # the parser validates finiteness, negative ages are legitimate here.
    assert _age_days(None, collected, now=collected - timedelta(days=1)) == pytest.approx(-1.0)


# Keep re-exports so the allowlist import in pyproject stays accurate.
__all__ = [
    "POSTING_LINE",
    "PROFILE_LINE",
    "posting_text",
    "profile_text",
]
