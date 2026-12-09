"""Per-user job scoring endpoints.

``POST /api/jobs/{id}/score`` scores one posting for the caller.
``POST /api/jobs/score`` scores a bounded selection of at most twenty postings by
explicit ids or by a signed Task 18 selection token, and returns truthful partial
results with per-posting failures.

Both endpoints resolve the caller's own model settings and explicit profile
before any provider call. An unknown posting is ``404``, a missing model or
profile is ``422``, and a malformed provider answer is ``502``. Nothing is
written when the caller has no explicit profile.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.auth import identity
from app.db import session_scope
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
        )
    except TokenError as error:
        raise _token_http_error(error) from None
    except (ModelError, MissingScoreModel, MissingScoreProfile) as error:
        raise _http_error(error) from None
    finally:
        if client is not None:
            await client.aclose()


__all__ = [
    "AllMatchingScoreSelection",
    "IdsScoreSelection",
    "MAX_SCORE_BATCH",
    "router",
]
