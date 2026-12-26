"""Per-user job scoring endpoints.

``POST /api/jobs/{id}/score`` scores one posting for the caller.
``POST /api/jobs/score`` scores a bounded selection of at most twenty postings by
explicit ids or by a signed Task 18 selection token, and returns truthful partial
results with per-posting failures.
``GET /api/jobs/scoring/status`` returns the caller's backlog counts, the last
auto-match outcome, and sanitized skipped reasons — never log-only.

Both mutating endpoints resolve the caller's own model settings and explicit
profile before any provider call. An unknown posting is ``404``, a missing
model or profile is ``422``, and a malformed provider answer is ``502``.
Nothing is written when the caller has no explicit profile.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.auth import identity
from app.db import session_scope
from app.demo import require_not_demo
from app.services.scoring import (
    MAX_SCORE_BATCH,
    BulkScoreResult,
    build_client,
    resolve_profile,
    score_ids,
    score_posting,
    select_token_ids,
)
from app.tables.identity import User
from domain.job_query import listed_conditions
from domain.llm import (
    LlmSettingsStore,
    ModelClient,
    ModelConfigurationError,
    ModelError,
    ModelResponseError,
    ModelUnavailable,
    UnsafeLlmPath,
)
from domain.scoring import (
    FORMULA_VERSION_V2,
    MalformedScoreOutput,
    MissingScoreModel,
    MissingScoreProfile,
    ScoreResult,
    UnknownScoreJob,
)
from domain.undo import TokenError

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}
MAX_TOKEN_LENGTH = 8192


class IdsScoreSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["ids"]
    ids: Annotated[list[UUID], Field(min_length=1, max_length=MAX_SCORE_BATCH)]


class AllMatchingScoreSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["all_matching"]
    token: Annotated[str, Field(min_length=1, max_length=MAX_TOKEN_LENGTH)]


ScoreSelection = Annotated[
    IdsScoreSelection | AllMatchingScoreSelection, Field(discriminator="kind")
]


class ScoringStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_pipeline: bool
    score_limit: int
    unscored_backlog: int
    last_match: BulkScoreResult | None = None
    skipped_reasons: list[str] = Field(default_factory=list)


def _llm_store(request: Request) -> LlmSettingsStore:
    return LlmSettingsStore(request.app.state.settings_store.data_dir)


def _transport(request: Request) -> Any:
    transport = getattr(request.app.state, "llm_transport", None)
    import httpx

    return transport if isinstance(transport, httpx.AsyncBaseTransport) else None


def _resolver(request: Request) -> Any:
    return getattr(request.app.state, "llm_resolver", None)


def _http_error(error: Exception) -> HTTPException:
    if isinstance(error, (MissingScoreModel, MissingScoreProfile, ModelConfigurationError)):
        status = 422
    elif isinstance(error, ModelUnavailable):
        status = 503
    else:
        status = 502
    return HTTPException(
        status_code=status, detail=str(error), headers=dict(_NO_STORE)
    )


def _token_http_error(error: TokenError) -> HTTPException:
    from domain.undo import TokenExpired, TokenKindMismatch, TokenUserMismatch

    if isinstance(error, TokenExpired):
        return HTTPException(status_code=410, detail="token has expired")
    if isinstance(error, TokenUserMismatch):
        return HTTPException(status_code=403, detail="token belongs to a different user")
    if isinstance(error, TokenKindMismatch):
        return HTTPException(status_code=400, detail="token is not valid for this endpoint")
    return HTTPException(status_code=400, detail="token is malformed")


async def _client_and_profile(
    request: Request, user: User
) -> tuple[ModelClient, Any, int]:
    try:
        stored = _llm_store(request).read(user.id)
    except UnsafeLlmPath:
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None
    client = build_client(
        stored,
        local_single_user=request.app.state.settings.local_single_user,
        transport=_transport(request),
        resolver=_resolver(request),
    )
    profile, version = await resolve_profile(request.app.state.profile_store, user.id)
    return client, profile, version


@router.post("/api/jobs/{job_id}/score", response_model=ScoreResult)
async def score_job(
    job_id: UUID,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ScoreResult:
    require_not_demo(request)
    response.headers.update(_NO_STORE)
    client: ModelClient | None = None
    try:
        client, profile, version = await _client_and_profile(request, user)
        stored = _llm_store(request).read(user.id)
        async with session_scope(user_id=user.id) as session:
            return await score_posting(
                session,
                user_id=user.id,
                posting_id=job_id,
                profile=profile,
                profile_version=version,
                settings=stored,
                client=client,
                formula_version=FORMULA_VERSION_V2,
            )
    except UnknownScoreJob as error:
        raise HTTPException(
            status_code=404, detail="Job not found", headers=dict(_NO_STORE)
        ) from error
    except (MalformedScoreOutput, ModelResponseError) as error:
        raise _http_error(error) from None
    except (ModelError, MissingScoreModel, MissingScoreProfile) as error:
        raise _http_error(error) from None
    finally:
        if client is not None:
            await client.aclose()


@router.post("/api/jobs/score", response_model=BulkScoreResult)
async def score_selection(
    body: ScoreSelection,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> BulkScoreResult:
    require_not_demo(request)
    response.headers.update(_NO_STORE)
    client: ModelClient | None = None
    try:
        client, profile, version = await _client_and_profile(request, user)
        stored = _llm_store(request).read(user.id)
        if isinstance(body, IdsScoreSelection):
            identifiers = list(body.ids)
        else:
            secret: str | None = request.app.state.settings.jwt_secret
            if not secret:
                raise HTTPException(
                    status_code=503,
                    detail="selection tokens are not configured",
                    headers=dict(_NO_STORE),
                )
            settings = await request.app.state.settings_store.get(user.id)
            async with session_scope(user_id=user.id) as session:
                identifiers = await select_token_ids(
                    session,
                    user_id=user.id,
                    token=body.token,
                    secret=secret,
                    blocked_companies=settings.blocked_companies,
                )
        return await score_ids(
            user_id=user.id,
            ids=identifiers,
            profile=profile,
            profile_version=version,
            settings=stored,
            client=client,
            formula_version=FORMULA_VERSION_V2,
        )
    except TokenError as error:
        raise _token_http_error(error) from None
    except (ModelError, MissingScoreModel, MissingScoreProfile) as error:
        raise _http_error(error) from None
    finally:
        if client is not None:
            await client.aclose()


@router.get("/api/jobs/scoring/status", response_model=ScoringStatus)
async def scoring_status(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ScoringStatus:
    response.headers.update(_NO_STORE)
    settings = await request.app.state.settings_store.get(user.id)
    async with session_scope(user_id=user.id) as session:
        from sqlalchemy import func, select

        from app.tables.jobs import JobPostingRow, UserJobStateRow
        from app.tables.scoring import JobScoreRow

        scored_subq = select(JobScoreRow.posting_id).where(
            JobScoreRow.user_id == user.id
        )
        seen_subq = select(UserJobStateRow.posting_id).where(
            UserJobStateRow.user_id == user.id
        )
        unscored = int(
            await session.scalar(
                select(func.count())
                .select_from(JobPostingRow)
                .where(
                    ~JobPostingRow.id.in_(scored_subq),
                    JobPostingRow.id.in_(seen_subq),
                    *listed_conditions(JobPostingRow),
                )
            )
            or 0
        )
    skipped: list[str] = []
    if not settings.auto_pipeline:
        skipped.append("auto_pipeline disabled")
    try:
        stored = _llm_store(request).read(user.id)
    except UnsafeLlmPath:
        stored = None
        skipped.append("model settings unavailable")
    if stored is not None:
        from app.services.automation import awaiting_background_consent, is_free_model

        if not is_free_model(stored.provider, stored.model):
            skipped.append("paid model not auto-scored: only free/local models")
        elif awaiting_background_consent(stored):
            skipped.append("remote model not confirmed for background scoring")
    runner = getattr(request.app.state, "automation_runner", None)
    # Per-user accessor only: a runner that predates it (the old global
    # last_match attribute) is never read here.
    accessor = getattr(runner, "last_match_for", None) if runner is not None else None
    last = accessor(user.id) if callable(accessor) else None
    return ScoringStatus(
        auto_pipeline=bool(settings.auto_pipeline),
        score_limit=int(settings.score_limit),
        unscored_backlog=unscored,
        last_match=last,
        skipped_reasons=skipped,
    )


__all__ = [
    "AllMatchingScoreSelection",
    "IdsScoreSelection",
    "MAX_SCORE_BATCH",
    "ScoringStatus",
    "router",
]
