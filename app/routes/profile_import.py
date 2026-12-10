"""Profile import antechamber: local document parsing plus draft commit.

This router is the profile-import surface shared with onboarding. It accepts
base64 uploads, parses them locally through :mod:`domain.extract` (no document
bytes are written anywhere), sends only the bounded extracted text to the
caller's own selected model (Task 30 ``LlmSettingsStore`` per request, or an
explicit test override), and returns either a sanitized draft profile or an
honest recovery outcome with paste/manual options. Commit reuses the existing
:class:`~app.profile_store.ProfileStore` write path, so the optimistic version
guard, atomic mirror, and previous-version backup all apply unchanged.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, cast
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError

from app.auth import identity
from app.demo import require_not_demo
from app.profile_store import (
    ProfileLimitError,
    ProfileSnapshot,
    ProfileStore,
    ProfileVersionConflict,
)
from app.settings_store import SettingsStore
from app.tables.identity import User
from domain.extract import (
    DEFAULT_MODEL_TIMEOUT_SECONDS,
    Completer,
    CVExtractionChain,
    ExtractionLimitError,
    ExtractionLimits,
    ExtractionOutcome,
    ExtractionTextTooLarge,
    ExtractionTooLarge,
    SelectedExtractor,
    UnavailableCompleter,
    build_selected_extractor,
    decode_uploads,
)
from domain.onboarding import (
    REMOTE_CV_CONSENT_ERROR,
    OnboardingError,
    OnboardingProvider,
    remote_cv_consent_required,
)
from domain.profile import CandidateProfile, sanitize_profile

logger = logging.getLogger("hireex.profile_import")

router = APIRouter()

DEFAULT_EMBEDDING_TIMEOUT_SECONDS = 5.0
CACHE_HEADERS = {"Cache-Control": "no-store"}

EmbeddingRefresh = Callable[[UUID, CandidateProfile], Awaitable[None]]


class ImportedFile(BaseModel):
    """One upload as the browser holds it; bytes exist only as base64 in transit."""

    model_config = ConfigDict(extra="forbid")

    name: str
    content_base64: str


class ProfileExtractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: list[ImportedFile] = Field(default_factory=list)
    text: str | None = None
    provider: OnboardingProvider = "none"
    model: str | None = None
    # Per-request consent for sending CV text to the resolved remote
    # provider. Never persisted and never inferred from stored settings.
    confirm_remote_cv: StrictBool = False


class ProfileCommitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: dict[str, Any]
    expected_version: StrictInt | None = Field(default=None, ge=0)


class ProfileCommitResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: CandidateProfile
    version: int


def install(
    app: Any,
    completer: Completer,
    *,
    limits: ExtractionLimits | None = None,
    model_timeout_seconds: float | None = None,
) -> CVExtractionChain:
    """Attach an explicit chain override to app state for tests and tools.

    Production resolves the caller's Task 30 selection per request; an explicit
    override set here wins for both this router and onboarding.
    """

    chain = CVExtractionChain(
        completer,
        limits=limits,
        model_timeout_seconds=(
            model_timeout_seconds
            if model_timeout_seconds is not None
            else DEFAULT_MODEL_TIMEOUT_SECONDS
        ),
    )
    app.state.profile_import_chain = chain
    return chain


def selected_for_request(request: Request, user_id: UUID) -> SelectedExtractor | None:
    """Resolve exactly this user's Task 30 selection from their own settings.

    Called per request; nothing is cached, so one user's client, key, or model
    can never serve another user's extraction.
    """

    settings_store: SettingsStore = request.app.state.settings_store
    app_settings = request.app.state.settings
    transport = getattr(request.app.state, "llm_transport", None)
    resolver = getattr(request.app.state, "llm_resolver", None)
    return build_selected_extractor(
        user_id,
        data_dir=settings_store.data_dir,
        local_single_user=bool(app_settings.local_single_user),
        transport=transport if isinstance(transport, httpx.AsyncBaseTransport) else None,
        resolver=resolver if callable(resolver) else None,
    )


def _store(request: Request) -> ProfileStore:
    store = getattr(request.app.state, "profile_store", None)
    if store is None:
        raise HTTPException(
            status_code=503,
            detail={"error": "profile_store_unavailable"},
            headers=CACHE_HEADERS,
        )
    return cast(ProfileStore, store)


def _embedding_timeout(request: Request) -> float:
    value = getattr(request.app.state, "profile_embedding_timeout", None)
    return float(value) if value is not None else DEFAULT_EMBEDDING_TIMEOUT_SECONDS


def _limit_response(errors: list[OnboardingError]) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={
            "error": "profile_import_limits",
            "errors": [error.model_dump(mode="json") for error in errors],
        },
        headers=CACHE_HEADERS,
    )


async def commit_draft_profile(
    profile_store: ProfileStore,
    user_id: UUID,
    candidate: CandidateProfile,
    expected_version: int | None,
    *,
    embedding_refresh: EmbeddingRefresh | None = None,
    embedding_timeout: float = DEFAULT_EMBEDDING_TIMEOUT_SECONDS,
) -> ProfileSnapshot:
    """Atomically commit the sanitized profile, then refresh embeddings best-effort.

    ``ProfileStore.replace`` owns the per-user lock, version guard, atomic mirror
    write, and previous-version backup. Nothing here may undo that durable write:
    an embedding failure or timeout is logged without content and ignored.
    """

    snapshot = await profile_store.replace(user_id, candidate, expected_version=expected_version)
    if embedding_refresh is not None:
        try:
            async with asyncio.timeout(embedding_timeout):
                await embedding_refresh(user_id, snapshot.profile)
        except Exception:
            logger.warning(
                "profile embedding refresh failed after commit; the profile is committed"
            )
    return snapshot


@router.post("/api/profile/import/extract", response_model=ExtractionOutcome)
async def extract_profile(
    body: ProfileExtractRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ExtractionOutcome:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    override = getattr(request.app.state, "profile_import_chain", None)
    selection = None if override is not None else selected_for_request(request, user.id)
    if override is not None:
        chain = cast(CVExtractionChain, override)
        provider: str = body.provider
        model = body.model
    elif selection is not None:
        chain = selection.extractor
        provider = selection.provider
        model = selection.model
    else:
        chain = CVExtractionChain(UnavailableCompleter())
        provider = body.provider
        model = body.model
    if "provider" in body.model_fields_set and body.provider == "none":
        provider, model = "none", None
    # The resolved stored provider governs consent — the body provider field
    # is a draft choice and never selects a remote endpoint on its own.
    if remote_cv_consent_required(provider, confirm_remote_cv=body.confirm_remote_cv):
        raise HTTPException(
            status_code=422,
            detail={
                "error": REMOTE_CV_CONSENT_ERROR,
                "detail": (
                    "The selected model sends the CV to an outside provider. "
                    "Retry this extraction with confirm_remote_cv set to true to "
                    "agree, or choose a local model."
                ),
            },
            headers=CACHE_HEADERS,
        )
    pasted = body.text or ""
    if len(pasted.encode("utf-8")) > chain.limits.max_text_bytes:
        raise _limit_response(
            [
                OnboardingError(
                    code="text_too_large",
                    message="Pasted text must be 10 MiB or smaller.",
                )
            ]
        )
    try:
        files, decode_errors = decode_uploads(
            [(item.name, item.content_base64) for item in body.files],
            limits=chain.limits,
        )
    except ExtractionLimitError as error:
        raise _limit_response(error.errors) from None
    try:
        return await chain.draft(
            files,
            pasted_text=pasted,
            provider=provider,
            model=model,
            decode_errors=decode_errors,
        )
    except (ExtractionTooLarge, ExtractionTextTooLarge) as error:
        raise _limit_response(
            [OnboardingError(code=error.code, message="This upload is too large.")]
        ) from None


@router.post("/api/profile/import/commit", response_model=ProfileCommitResult)
async def commit_profile(
    body: ProfileCommitRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ProfileCommitResult:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        candidate = sanitize_profile(body.profile)
    except (ValidationError, ValueError):
        raise HTTPException(
            status_code=422,
            detail={"error": "profile_invalid"},
            headers=CACHE_HEADERS,
        ) from None
    refresh: EmbeddingRefresh | None = getattr(request.app.state, "profile_embedding_refresh", None)
    try:
        snapshot = await commit_draft_profile(
            _store(request),
            user.id,
            candidate,
            body.expected_version,
            embedding_refresh=refresh,
            embedding_timeout=_embedding_timeout(request),
        )
    except ProfileVersionConflict as error:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "profile_version_conflict",
                "expected_version": error.expected,
                "current_version": error.current,
            },
            headers=CACHE_HEADERS,
        ) from None
    except ProfileLimitError as error:
        raise HTTPException(
            status_code=422,
            detail={"error": "profile_too_large", "message": str(error)},
            headers=CACHE_HEADERS,
        ) from None
    return ProfileCommitResult(profile=snapshot.profile, version=snapshot.version)
