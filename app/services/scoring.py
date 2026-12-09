"""Per-user scoring service: profile/model resolution, claim, persistence, bulk.

Scoring runs only when the caller has an explicit stored profile and a usable
per-user model provider. The model sees only the sanitized profile and the
posting text; no CV bytes are read.

Concurrency is settled inside the database: each (user, posting) score takes a
transaction-scoped advisory lock before reading the existing row, so two
concurrent requests cannot both call the provider or write twice. The second
waits, then sees the first committed row and returns it without a second charge.

Bulk scoring is bounded and truthful: each posting is scored in its own
transaction, an unknown posting or provider failure is reported for that posting
alone, and successful results are returned alongside the failures.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Any
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.profile_store import ProfileStore
from app.tables.jobs import JobPostingRow
from app.tables.scoring import JobScoreRow
from domain.job_query import JobFilter, query_jobs
from domain.llm import (
    CUSTOM_PROVIDER_NAMES,
    DEFAULT_APPLE_LOCAL_MODEL,
    DEFAULT_OWN_KEY_MODEL,
    AnthropicCompatibleClient,
    AppleLocalModelClient,
    LlmStoredSettings,
    LocalModelClient,
    ModelClient,
    ModelConfigurationError,
    ModelError,
    ModelResponseError,
    ModelUnavailable,
    OpenAiCompatibleClient,
    OwnKeyClient,
    Usage,
)
from domain.profile import CandidateProfile
from domain.scoring import (
    FORMULA_VERSION_V2,
    MalformedScoreOutput,
    MissingScoreModel,
    MissingScoreProfile,
    ScoreResult,
    ScoringError,
    UnknownScoreJob,
    build_score_request,
    compute_freshness,
    compute_score,
    parse_model_output,
    posting_text,
    profile_text,
)
from domain.undo import TokenError

MAX_SCORE_BATCH = 20
MAX_SCORE_CONCURRENCY = 10
_FORBIDDEN_FILTER_KEYS = frozenset({"blocked_companies"})
Resolver = Callable[[str, int], Sequence[str]]


class ScoreFailure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    posting_id: UUID
    status: int
    detail: str


class BulkScoreResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    results: list[ScoreResult]
    errors: list[ScoreFailure]


async def resolve_profile(
    profile_store: ProfileStore, user_id: UUID
) -> tuple[CandidateProfile, int]:
    """Return the stored profile and version, or refuse scoring without one."""

    snapshot = await profile_store.get(user_id)
    if snapshot.version == 0 or snapshot.profile == CandidateProfile():
        raise MissingScoreProfile("an explicit profile is required before scoring")
    return snapshot.profile, snapshot.version


def _configured_model(settings: LlmStoredSettings) -> str:
    if settings.model:
        return settings.model
    if settings.provider == "own_key":
        return DEFAULT_OWN_KEY_MODEL
    if settings.provider == "apple_local":
        return DEFAULT_APPLE_LOCAL_MODEL
    return "local"


def build_client(
    settings: LlmStoredSettings,
    *,
    local_single_user: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver | None = None,
) -> ModelClient:
    """Build the caller's selected client; refuse a missing provider explicitly."""

    if settings.provider == "none":
        raise MissingScoreModel("no model provider is configured")
    if settings.provider == "own_key":
        if not settings.api_key:
            raise MissingScoreModel("an OpenRouter API key is required")
        return OwnKeyClient(settings.api_key, model=settings.model, transport=transport)
    if settings.provider in CUSTOM_PROVIDER_NAMES:
        if not settings.custom_base_url:
            raise MissingScoreModel("a custom base URL is required")
        if not settings.model:
            raise MissingScoreModel("a model name is required")
        if not settings.api_key:
            raise MissingScoreModel("an API key is required")
        if settings.provider == "openai_compatible":
            return OpenAiCompatibleClient(
                settings.api_key,
                settings.custom_base_url,
                model=settings.model,
                transport=transport,
                resolver=resolver,
            )
        return AnthropicCompatibleClient(
            settings.api_key,
            settings.custom_base_url,
            model=settings.model,
            transport=transport,
            resolver=resolver,
        )
    if settings.provider == "apple_local":
        if not local_single_user:
            raise MissingScoreModel("a remote deployment cannot use an on-device model")
        return AppleLocalModelClient()
    if not local_single_user:
        raise MissingScoreModel("a remote deployment cannot use a local model")
    if not settings.local_base_url:
        raise MissingScoreModel("a local base URL is required")
    if not settings.model:
        raise MissingScoreModel("a local model name is required")
    return LocalModelClient(
        settings.local_base_url, transport=transport, resolver=resolver
    )


def _result(row: JobScoreRow) -> ScoreResult:
    usage = Usage(
        prompt_tokens=row.prompt_tokens,
        completion_tokens=row.completion_tokens,
        total_tokens=row.total_tokens,
        cost_usd=row.cost_usd,
        measured=row.prompt_tokens is not None and row.completion_tokens is not None,
    )
    if int(row.formula_version) != FORMULA_VERSION_V2:
        # v1 rows are never reinterpreted: no assessment/multipliers/tier.
        return ScoreResult(
            posting_id=row.posting_id,
            score=float(row.score),
            raw_score=float(row.raw_score),
            model_fit=float(row.model_fit),
            freshness=float(row.freshness),
            criteria=list(row.criteria or []),
            evidence=list(row.evidence or []),
            missing_requirements=list(row.missing_requirements or []),
            reasoning=row.reasoning,
            tailoring=row.tailoring,
            model=row.model,
            provider=row.provider,
            profile_version=int(row.profile_version),
            usage=usage,
            cost_usd=row.cost_usd,
            created_at=row.created_at,
            updated_at=row.updated_at,
            formula_version=1,
            assessment={},
            haircut_multiplier=None,
            age_multiplier=None,
            tier=None,
            recommendation=None,
        )
    # Persisted from V2Assessment.model_dump(mode="json"): plain numbers.
    raw_assessment = row.assessment or {}
    flat: dict[str, float] = {str(k): float(v) for k, v in raw_assessment.items()}
    return ScoreResult(
        posting_id=row.posting_id,
        score=float(row.score),
        raw_score=float(row.raw_score),
        model_fit=float(row.model_fit),
        freshness=float(row.freshness),
        criteria=list(row.criteria or []),
        evidence=list(row.evidence or []),
        missing_requirements=list(row.missing_requirements or []),
        reasoning=row.reasoning,
        tailoring=row.tailoring,
        model=row.model,
        provider=row.provider,
        profile_version=int(row.profile_version),
        usage=usage,
        cost_usd=row.cost_usd,
        created_at=row.created_at,
        updated_at=row.updated_at,
        formula_version=FORMULA_VERSION_V2,
        assessment=flat,
        haircut_multiplier=float(row.haircut_multiplier)
        if row.haircut_multiplier is not None
        else None,
        age_multiplier=float(row.age_multiplier)
        if row.age_multiplier is not None
        else None,
        tier=row.tier,
        recommendation=row.recommendation,
    )


def posting_text_hash(posting: Any) -> str:
    """SHA-256 of the exact text evidence was grounded against."""

    return sha256(posting_text(posting).encode("utf-8")).hexdigest()


def _age_days(
    posted_at: datetime | None,
    collected_at: datetime,
    *,
    now: datetime | None = None,
) -> float:
    """Days between a posting and ``now`` (posted wins, collected is fallback).

    Negative ages (future-dated postings) are returned as-is: the v2 age
    multiplier treats ages at or below the grace window as full. ``now`` is
    injectable so deterministic tests do not depend on the wall clock."""

    reference = posted_at or collected_at
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)
    return (moment - reference).total_seconds() / 86400.0


def _matches(
    stored: JobScoreRow,
    *,
    profile_version: int,
    settings: LlmStoredSettings,
    posting_hash: str,
    formula_version: int = 1,
) -> bool:
    return (
        int(stored.profile_version) == profile_version
        and stored.posting_hash == posting_hash
        and stored.provider == settings.provider
        and stored.requested_model == _configured_model(settings)
        and int(stored.formula_version) == int(formula_version)
    )


async def score_posting(
    session: AsyncSession,
    *,
    user_id: UUID,
    posting_id: UUID,
    profile: CandidateProfile,
    profile_version: int,
    settings: LlmStoredSettings,
    client: ModelClient,
    formula_version: int = 1,
    now: datetime | None = None,
) -> ScoreResult:
    """Score one posting once, under a transactional claim.

    ``formula_version`` selects the cache key and the persisted formula:
    ``1`` (default, existing callers) keeps legacy semantics, ``2`` requests
    the v2 assessment. The cache never reuses a row of the other version.
    ``now`` is the scoring instant used for the real posting age; it is
    injectable for deterministic tests."""

    if settings.provider == "none":
        raise MissingScoreModel("no model provider is configured")

    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"score:{user_id}:{posting_id}"},
    )
    existing = await session.get(JobScoreRow, (user_id, posting_id))
    posting = await session.get(JobPostingRow, posting_id)
    if posting is None:
        raise UnknownScoreJob(posting_id)
    posting_hash = posting_text_hash(posting)
    if existing is not None and _matches(
        existing,
        profile_version=profile_version,
        settings=settings,
        posting_hash=posting_hash,
        formula_version=formula_version,
    ):
        return _result(existing)

    result = await client.complete(
        build_score_request(
            profile,
            posting,
            model=_configured_model(settings),
            reasoning=settings.reasoning,
        )
    )
    moment = now or datetime.now(UTC)
    age_days = _age_days(posting.posted_at, posting.collected_at, now=moment)
    parsed = parse_model_output(
        result.content,
        posting_text=posting_text(posting),
        profile_text=profile_text(profile),
        age_days=age_days,
    )
    freshness = compute_freshness(posting.posted_at, posting.collected_at, now=moment)
    computation = parsed.v2_computation
    if parsed.formula_version == FORMULA_VERSION_V2 and computation is not None:
        # score = v2 final; raw_score/model_fit stay the positive base.
        score = computation.final_score
        assessment: dict[str, Any] = computation.assessment.model_dump(mode="json")
        haircut = Decimal(str(computation.haircut_multiplier))
        age_mult = Decimal(str(computation.age_multiplier))
        tier: str | None = computation.tier
        recommendation: str | None = computation.recommendation
    else:
        score = compute_score(parsed.model_fit, freshness)
        assessment = {}
        haircut = None
        age_mult = None
        tier = None
        recommendation = None

    values: dict[str, Any] = {
        "user_id": user_id,
        "posting_id": posting_id,
        "score": Decimal(str(score)),
        "raw_score": Decimal(str(parsed.model_fit)),
        "model_fit": Decimal(str(parsed.model_fit)),
        "freshness": Decimal(str(freshness)),
        "criteria": [item.model_dump(mode="json") for item in parsed.criteria],
        "evidence": [item.model_dump(mode="json") for item in parsed.evidence],
        "missing_requirements": parsed.missing_requirements,
        "reasoning": parsed.reasoning,
        "tailoring": parsed.tailoring,
        "model": result.model,
        "requested_model": _configured_model(settings),
        "provider": result.provider,
        "prompt_tokens": result.usage.prompt_tokens,
        "completion_tokens": result.usage.completion_tokens,
        "total_tokens": result.usage.total_tokens,
        "cost_usd": result.usage.cost_usd,
        "latency_ms": Decimal(str(round(result.latency_ms, 3))),
        "profile_version": profile_version,
        "posting_hash": posting_hash,
        "formula_version": parsed.formula_version,
        "assessment": assessment,
        "haircut_multiplier": haircut,
        "age_multiplier": age_mult,
        "tier": tier,
        "recommendation": recommendation,
        "updated_at": datetime.now(UTC),
    }
    statement = pg_insert(JobScoreRow).values(**values)
    statement = statement.on_conflict_do_update(
        index_elements=[JobScoreRow.user_id, JobScoreRow.posting_id],
        set_={
            key: value
            for key, value in values.items()
            if key not in {"user_id", "posting_id"}
        },
    )
    await session.execute(statement)
    stored = (
        await session.execute(
            select(JobScoreRow).where(
                JobScoreRow.user_id == user_id,
                JobScoreRow.posting_id == posting_id,
            )
        )
    ).scalar_one()
    # The upsert writes through the INSERT ... ON CONFLICT path; the
    # identity-mapped instance may still hold the pre-upsert attributes, so
    # refresh before reading the audited v2 fields.
    await session.refresh(stored)
    return _result(stored)


def _failure(posting_id: UUID, error: Exception) -> ScoreFailure:
    if isinstance(error, UnknownScoreJob):
        return ScoreFailure(
            posting_id=posting_id, status=404, detail="Job not found"
        )
    if isinstance(error, ModelConfigurationError):
        return ScoreFailure(posting_id=posting_id, status=422, detail=str(error))
    if isinstance(error, ModelUnavailable):
        return ScoreFailure(posting_id=posting_id, status=503, detail=str(error))
    if isinstance(error, (MalformedScoreOutput, ModelResponseError)):
        return ScoreFailure(posting_id=posting_id, status=502, detail=str(error))
    if isinstance(error, MissingScoreModel):
        return ScoreFailure(posting_id=posting_id, status=422, detail=str(error))
    return ScoreFailure(posting_id=posting_id, status=500, detail="scoring failed")


async def score_ids(
    *,
    user_id: UUID,
    ids: Sequence[UUID],
    profile: CandidateProfile,
    profile_version: int,
    settings: LlmStoredSettings,
    client: ModelClient,
    formula_version: int = 1,
) -> BulkScoreResult:
    """Score up to ``MAX_SCORE_BATCH`` distinct postings with failure containment."""

    unique: list[UUID] = []
    for identifier in ids:
        if identifier not in unique:
            unique.append(identifier)
    selected = unique[:MAX_SCORE_BATCH]
    semaphore = asyncio.Semaphore(MAX_SCORE_CONCURRENCY)

    async def _score_one(posting_id: UUID) -> ScoreResult | ScoreFailure:
        async with semaphore:
            try:
                async with session_scope(user_id=user_id) as session:
                    return await score_posting(
                        session,
                        user_id=user_id,
                        posting_id=posting_id,
                        profile=profile,
                        profile_version=profile_version,
                        settings=settings,
                        client=client,
                        formula_version=formula_version,
                    )
            except (ScoringError, ModelError, UnknownScoreJob) as error:
                return _failure(posting_id, error)

    # TaskGroup bounds fan-out to the semaphore and, on outer cancellation or
    # an unexpected per-item exception, cancels siblings and awaits them, so
    # no orphan scoring task survives. gather preserves input order, so the
    # result/error mapping stays deterministic.
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(_score_one(posting_id)) for posting_id in selected]
    outcomes = [task.result() for task in tasks]
    results = [item for item in outcomes if isinstance(item, ScoreResult)]
    errors = [item for item in outcomes if isinstance(item, ScoreFailure)]
    return BulkScoreResult(results=results, errors=errors)


async def select_token_ids(
    session: AsyncSession,
    *,
    user_id: UUID,
    token: str,
    secret: str,
    blocked_companies: Sequence[str],
) -> list[UUID]:
    """Resolve a Task 18 selection token to at most ``MAX_SCORE_BATCH`` ids."""

    from domain.undo import decode_selection_token

    decoded = decode_selection_token(secret, token, user_id=user_id)
    if _FORBIDDEN_FILTER_KEYS.intersection(decoded.filters):
        raise TokenError("selection token carries a client blocklist")
    try:
        stored = JobFilter.model_validate(decoded.filters)
    except ValidationError:
        raise TokenError("selection token filter is invalid") from None
    effective = stored.with_blocked(blocked_companies).model_copy(
        update={"page": 1, "page_size": MAX_SCORE_BATCH}
    )
    page = await query_jobs(session, user_id=user_id, filter=effective)
    return [item.id for item in page.items]


__all__ = [
    "MAX_SCORE_BATCH",
    "MAX_SCORE_CONCURRENCY",
    "BulkScoreResult",
    "ScoreFailure",
    "build_client",
    "resolve_profile",
    "score_ids",
    "score_posting",
    "select_token_ids",
]
