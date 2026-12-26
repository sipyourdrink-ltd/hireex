"""Grounded posting-field structuring endpoints.

``POST /api/jobs/{id}/posting-fields`` structures one stored posting from its own
text. The deterministic extraction always runs; a configured model may only add
candidates that are re-grounded against the same text, so an invented value is
never reported. Without a model the response is still complete, with
``provider: "none"`` and ``model: null``. A model failure is contained: the
deterministic result is returned with ``model_error`` set.

Results are remembered per user and posting. A repeat call with unchanged text
returns the stored result without calling the model again; ``force=true`` reruns.
User overrides are kept separately, survive reruns, and are labelled
``override`` with no posting evidence. The store is process-local on purpose:
persistence is owned by the migration task.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from app.auth import identity
from app.db import session_scope
from app.demo import require_not_demo
from app.services.scoring import build_client
from app.tables.identity import User
from app.tables.jobs import JobPostingRow
from domain.llm import (
    DEFAULT_OWN_KEY_MODEL,
    LlmSettingsStore,
    LlmStoredSettings,
    ModelError,
    UnsafeLlmPath,
    Usage,
)
from domain.posting_fields import (
    FIELD_NAMES,
    FieldResult,
    StructureError,
    absent_names,
    apply_model_output,
    apply_overrides,
    build_structure_request,
    evidenced_names,
    extract_fields,
    posting_fields_text,
    validate_overrides,
)
from domain.scoring import ScoringError
from domain.sources.removed import removal_list

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}

StructureKey = tuple[UUID, UUID]


@dataclass(frozen=True)
class _StoredStructure:
    fields: dict[str, FieldResult]
    overrides: dict[str, Any]
    text_sha256: str
    provider: str
    model: str | None
    usage: Usage
    model_error: str | None
    created_at: datetime


class PostingFieldsStore:
    """Process-local per-user structure and override memory."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._items: dict[StructureKey, _StoredStructure] = {}

    async def get(self, user_id: UUID, posting_id: UUID) -> _StoredStructure | None:
        async with self._lock:
            return self._items.get((user_id, posting_id))

    async def put(self, user_id: UUID, posting_id: UUID, value: _StoredStructure) -> None:
        async with self._lock:
            self._items[(user_id, posting_id)] = value

    async def replace_overrides(
        self, user_id: UUID, posting_id: UUID, overrides: dict[str, Any]
    ) -> _StoredStructure | None:
        async with self._lock:
            stored = self._items.get((user_id, posting_id))
            if stored is None:
                return None
            updated = _StoredStructure(
                fields=stored.fields,
                overrides=overrides,
                text_sha256=stored.text_sha256,
                provider=stored.provider,
                model=stored.model,
                usage=stored.usage,
                model_error=stored.model_error,
                created_at=stored.created_at,
            )
            self._items[(user_id, posting_id)] = updated
            return updated


class OverridePatch(BaseModel):
    """Only the provided fields change; an explicit ``null`` clears a correction."""

    model_config = ConfigDict(extra="forbid")

    role_title: str | None = None
    company_title: str | None = None
    role_location: str | None = None
    work_type: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    keywords_extracted: list[str] | None = None


class PostingFieldsView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    posting_id: UUID
    fields: dict[str, FieldResult]
    evidenced: list[str]
    absent: list[str]
    overrides: dict[str, Any]
    provider: str
    model: str | None
    usage: Usage
    model_error: str | None
    rerun: bool
    text_sha256: str
    created_at: datetime


def _store(request: Request) -> PostingFieldsStore:
    store = getattr(request.app.state, "posting_fields_store", None)
    if not isinstance(store, PostingFieldsStore):
        store = PostingFieldsStore()
        request.app.state.posting_fields_store = store
    return store


def _llm_store(request: Request) -> LlmSettingsStore:
    return LlmSettingsStore(request.app.state.settings_store.data_dir)


def _transport(request: Request) -> Any:
    import httpx

    transport = getattr(request.app.state, "llm_transport", None)
    return transport if isinstance(transport, httpx.AsyncBaseTransport) else None


def _resolver(request: Request) -> Any:
    return getattr(request.app.state, "llm_resolver", None)


def _requested_model(stored: LlmStoredSettings) -> str:
    if stored.model:
        return stored.model
    if stored.provider == "own_key":
        return DEFAULT_OWN_KEY_MODEL
    return "local"


def _safe_apply(
    base: dict[str, FieldResult], overrides: dict[str, Any]
) -> dict[str, FieldResult]:
    try:
        return apply_overrides(base, overrides)
    except ValueError:
        cleaned: dict[str, Any] = {}
        for name, value in overrides.items():
            candidate = {**cleaned, name: value}
            try:
                validate_overrides(candidate, base)
            except ValueError:
                continue
            cleaned = candidate
        return apply_overrides(base, cleaned) if cleaned else dict(base)


def _view(
    posting_id: UUID, stored: _StoredStructure, *, rerun: bool
) -> PostingFieldsView:
    fields = _safe_apply(stored.fields, stored.overrides) if stored.overrides else stored.fields
    return PostingFieldsView(
        posting_id=posting_id,
        fields=fields,
        evidenced=evidenced_names(fields),
        absent=absent_names(fields),
        overrides=dict(stored.overrides),
        provider=stored.provider,
        model=stored.model,
        usage=stored.usage,
        model_error=stored.model_error,
        rerun=rerun,
        text_sha256=stored.text_sha256,
        created_at=stored.created_at,
    )


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=404, detail="Job not found", headers=dict(_NO_STORE)
    )


async def _load_posting(user: User, posting_id: UUID) -> JobPostingRow:
    async with session_scope(user_id=user.id) as session:
        posting = await session.get(JobPostingRow, posting_id)
    if posting is None or removal_list().posting(posting.source, posting.company, posting.url):
        raise _not_found()
    return posting


@router.post("/api/jobs/{job_id}/posting-fields", response_model=PostingFieldsView)
async def structure_posting(
    job_id: UUID,
    request: Request,
    response: Response,
    force: bool = False,
    user: User = Depends(identity),
) -> PostingFieldsView:
    require_not_demo(request)
    response.headers.update(_NO_STORE)
    posting = await _load_posting(user, job_id)
    text = posting_fields_text(posting)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    store = _store(request)

    cached = await store.get(user.id, job_id)
    if cached is not None and not force and cached.text_sha256 == digest:
        return _view(job_id, cached, rerun=False)

    base = extract_fields(posting)
    provider: str = "none"
    model: str | None = None
    usage = Usage()
    model_error: str | None = None
    try:
        stored_settings = _llm_store(request).read(user.id)
    except UnsafeLlmPath:
        raise HTTPException(
            status_code=500, detail="model settings are unavailable", headers=dict(_NO_STORE)
        ) from None

    if stored_settings.provider != "none":
        provider = stored_settings.provider
        client = None
        try:
            client = build_client(
                stored_settings,
                local_single_user=request.app.state.settings.local_single_user,
                transport=_transport(request),
                resolver=_resolver(request),
            )
            result = await client.complete(
                build_structure_request(posting, model=_requested_model(stored_settings))
            )
            base, _rejected = apply_model_output(base, result.content, text)
            provider = result.provider
            model = result.model
            usage = result.usage
        except (ModelError, ScoringError, StructureError) as error:
            model_error = str(error) or error.__class__.__name__
        finally:
            if client is not None:
                await client.aclose()

    stored = _StoredStructure(
        fields=base,
        overrides=cached.overrides if cached is not None else {},
        text_sha256=digest,
        provider=provider,
        model=model,
        usage=usage,
        model_error=model_error,
        created_at=datetime.now(UTC),
    )
    await store.put(user.id, job_id, stored)
    return _view(job_id, stored, rerun=True)


@router.get("/api/jobs/{job_id}/posting-fields", response_model=PostingFieldsView)
async def read_posting_fields(
    job_id: UUID,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> PostingFieldsView:
    response.headers.update(_NO_STORE)
    stored = await _store(request).get(user.id, job_id)
    if stored is None:
        raise HTTPException(
            status_code=404,
            detail="posting has not been structured yet",
            headers=dict(_NO_STORE),
        )
    return _view(job_id, stored, rerun=False)


@router.put("/api/jobs/{job_id}/posting-fields/overrides", response_model=PostingFieldsView)
async def set_posting_overrides(
    job_id: UUID,
    patch: OverridePatch,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> PostingFieldsView:
    require_not_demo(request)
    response.headers.update(_NO_STORE)
    store = _store(request)
    stored = await store.get(user.id, job_id)
    if stored is None:
        raise HTTPException(
            status_code=404,
            detail="posting has not been structured yet",
            headers=dict(_NO_STORE),
        )
    overrides = dict(stored.overrides)
    for name in patch.model_fields_set:
        if name not in FIELD_NAMES:
            continue
        value = getattr(patch, name)
        if value is None:
            overrides.pop(name, None)
        else:
            overrides[name] = value
    try:
        overrides = validate_overrides(overrides, stored.fields)
    except ValueError as error:
        raise HTTPException(
            status_code=422, detail=str(error), headers=dict(_NO_STORE)
        ) from None
    updated = await store.replace_overrides(user.id, job_id, overrides)
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail="posting has not been structured yet",
            headers=dict(_NO_STORE),
        )
    return _view(job_id, updated, rerun=False)


@router.delete("/api/jobs/{job_id}/posting-fields/overrides", response_model=PostingFieldsView)
async def clear_posting_overrides(
    job_id: UUID,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> PostingFieldsView:
    require_not_demo(request)
    response.headers.update(_NO_STORE)
    updated = await _store(request).replace_overrides(user.id, job_id, {})
    if updated is None:
        raise HTTPException(
            status_code=404,
            detail="posting has not been structured yet",
            headers=dict(_NO_STORE),
        )
    return _view(job_id, updated, rerun=False)


__all__ = [
    "OverridePatch",
    "PostingFieldsStore",
    "PostingFieldsView",
    "router",
]
