"""Per-user job action, archive, note, history, and company-block endpoints.

Every mutation is scoped to the caller: it writes only that user's
``user_job_states`` row, audit event, or ``blocked_companies`` setting. The
shared posting corpus is read, never changed. Bulk actions validate the whole
request before writing and run in one transaction, so a rejected batch leaves
no partial state. An unknown posting is ``404``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.auth import identity
from app.db import session_scope
from app.services.actions import (
    MAX_BULK,
    MAX_NOTE_LENGTH,
    MAX_REASON_LENGTH,
    Action,
    ActionResult,
    BulkActionResult,
    JobHistory,
    JobState,
    ReviewConflict,
    ReviewedState,
    UnknownJob,
    bulk_record_action,
    bulk_record_archive,
    get_history,
    get_state,
    record_action,
    record_archive,
    record_note,
    set_company_block,
)
from app.services.selection import (
    SelectionActionResult,
    SelectionFilterError,
    SelectionTooLarge,
    apply_all_matching,
    apply_ids,
    mint_selection_token,
    normalize_selection_filter,
    undo_selection,
)
from app.tables.identity import User
from domain.undo import (
    MAX_TOKEN_LENGTH,
    TokenError,
    TokenExpired,
    TokenKindMismatch,
    TokenUserMismatch,
    UndoConflict,
)

router = APIRouter()

_NO_STORE = {"Cache-Control": "no-store"}
MAX_REQUEST_BYTES = 8 * 1024 * 1024


class ActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Action
    reason: Annotated[str, Field(max_length=MAX_REASON_LENGTH)] | None = None


class BulkActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_ids: Annotated[list[UUID], Field(min_length=1, max_length=MAX_BULK)]
    action: Action
    reason: Annotated[str, Field(max_length=MAX_REASON_LENGTH)] | None = None


class ArchiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    archived: bool


class BulkArchiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_ids: Annotated[list[UUID], Field(min_length=1, max_length=MAX_BULK)]
    archived: bool


class NoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: Annotated[str, Field(max_length=MAX_NOTE_LENGTH)] | None = None
    reason: Annotated[str, Field(max_length=MAX_REASON_LENGTH)] | None = None


class BlockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company: Annotated[str, Field(min_length=1, max_length=200)]
    blocked: bool = True


class BlockResult(BaseModel):
    blocked: bool
    blocked_companies: list[str]


class SelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filter: dict[str, Any] = Field(default_factory=dict)


class SelectionTokenResponse(BaseModel):
    token: str
    expires_at: datetime


class IdsSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["ids"]
    expected: ReviewedState | None = None
    ids: Annotated[list[UUID], Field(min_length=1, max_length=MAX_BULK)]


class AllMatchingSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["all_matching"]
    token: Annotated[str, Field(min_length=1, max_length=MAX_TOKEN_LENGTH)]


Selection = Annotated[IdsSelection | AllMatchingSelection, Field(discriminator="kind")]


class ApplySelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selection: Selection
    action: Action
    reason: Annotated[str, Field(max_length=MAX_REASON_LENGTH)] | None = None


class UndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: Annotated[str, Field(min_length=1, max_length=MAX_TOKEN_LENGTH)]


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Job not found")


def _token_secret(request: Request) -> str:
    secret: str | None = request.app.state.settings.jwt_secret
    if not secret:
        raise HTTPException(
            status_code=503,
            detail="selection and undo tokens are not configured",
        )
    return secret


def _guard_request_size(request: Request) -> None:
    raw = request.headers.get("content-length")
    if raw is None:
        return
    try:
        length = int(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid content length") from None
    if length < 0 or length > MAX_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail="request body is too large")


def _token_http_error(error: TokenError) -> HTTPException:
    if isinstance(error, TokenExpired):
        return HTTPException(status_code=410, detail="token has expired")
    if isinstance(error, TokenUserMismatch):
        return HTTPException(status_code=403, detail="token belongs to a different user")
    if isinstance(error, TokenKindMismatch):
        return HTTPException(status_code=400, detail="token is not valid for this endpoint")
    return HTTPException(status_code=400, detail="token is malformed")


@router.get("/api/jobs/{job_id}/state", response_model=JobState)
async def job_state(
    job_id: UUID,
    response: Response,
    user: User = Depends(identity),
) -> JobState:
    response.headers.update(_NO_STORE)
    async with session_scope(user_id=user.id) as session:
        try:
            return await get_state(session, user_id=user.id, posting_id=job_id)
        except UnknownJob as error:
            raise _not_found() from error


@router.get("/api/jobs/{job_id}/history", response_model=JobHistory)
async def job_history(
    job_id: UUID,
    response: Response,
    user: User = Depends(identity),
) -> JobHistory:
    response.headers.update(_NO_STORE)
    async with session_scope(user_id=user.id) as session:
        try:
            return await get_history(session, user_id=user.id, posting_id=job_id)
        except UnknownJob as error:
            raise _not_found() from error


@router.post("/api/jobs/{job_id}/action", response_model=ActionResult)
async def apply_action(
    job_id: UUID,
    body: ActionRequest,
    response: Response,
    user: User = Depends(identity),
) -> ActionResult:
    response.headers.update(_NO_STORE)
    async with session_scope(user_id=user.id) as session:
        try:
            return await record_action(
                session,
                user_id=user.id,
                posting_id=job_id,
                action=body.action,
                reason=body.reason,
            )
        except UnknownJob as error:
            raise _not_found() from error


@router.post("/api/jobs/{job_id}/archive", response_model=ActionResult)
async def archive_job(
    job_id: UUID,
    body: ArchiveRequest,
    response: Response,
    user: User = Depends(identity),
) -> ActionResult:
    response.headers.update(_NO_STORE)
    async with session_scope(user_id=user.id) as session:
        try:
            return await record_archive(
                session, user_id=user.id, posting_id=job_id, archived=body.archived
            )
        except UnknownJob as error:
            raise _not_found() from error


@router.put("/api/jobs/{job_id}/note", response_model=JobState)
async def note_job(
    job_id: UUID,
    body: NoteRequest,
    response: Response,
    user: User = Depends(identity),
) -> JobState:
    response.headers.update(_NO_STORE)
    async with session_scope(user_id=user.id) as session:
        try:
            result = await record_note(
                session,
                user_id=user.id,
                posting_id=job_id,
                note=body.note,
                reason=body.reason,
            )
        except UnknownJob as error:
            raise _not_found() from error
    return result.current


@router.post("/api/jobs/actions/bulk", response_model=BulkActionResult)
async def apply_bulk_action(
    body: BulkActionRequest,
    response: Response,
    user: User = Depends(identity),
) -> BulkActionResult:
    response.headers.update(_NO_STORE)
    async with session_scope(user_id=user.id) as session:
        try:
            return await bulk_record_action(
                session,
                user_id=user.id,
                job_ids=body.job_ids,
                action=body.action,
                reason=body.reason,
            )
        except UnknownJob as error:
            raise _not_found() from error


@router.post("/api/jobs/archive/bulk", response_model=BulkActionResult)
async def archive_bulk(
    body: BulkArchiveRequest,
    response: Response,
    user: User = Depends(identity),
) -> BulkActionResult:
    response.headers.update(_NO_STORE)
    async with session_scope(user_id=user.id) as session:
        try:
            return await bulk_record_archive(
                session,
                user_id=user.id,
                job_ids=body.job_ids,
                archived=body.archived,
            )
        except UnknownJob as error:
            raise _not_found() from error


@router.post("/api/jobs/selection", response_model=SelectionTokenResponse)
async def create_selection(
    request: Request,
    body: SelectionRequest,
    response: Response,
    user: User = Depends(identity),
) -> SelectionTokenResponse:
    response.headers.update(_NO_STORE)
    _guard_request_size(request)
    secret = _token_secret(request)
    try:
        filter = normalize_selection_filter(body.filter)
    except SelectionFilterError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    token, expires_at = mint_selection_token(secret, user_id=user.id, filter=filter)
    return SelectionTokenResponse(token=token, expires_at=expires_at)


@router.post("/api/jobs/actions", response_model=SelectionActionResult)
async def apply_selection_action(
    request: Request,
    body: ApplySelectionRequest,
    response: Response,
    user: User = Depends(identity),
) -> SelectionActionResult:
    response.headers.update(_NO_STORE)
    _guard_request_size(request)
    secret = _token_secret(request)
    settings = (
        await request.app.state.settings_store.get(user.id)
        if isinstance(body.selection, AllMatchingSelection)
        else None
    )
    try:
        async with session_scope(user_id=user.id) as session:
            if isinstance(body.selection, IdsSelection):
                return await apply_ids(
                    session,
                    user_id=user.id,
                    ids=body.selection.ids,
                    expected=body.selection.expected,
                    action=body.action,
                    reason=body.reason,
                    secret=secret,
                )
            if settings is None:
                raise HTTPException(status_code=503, detail="settings are not available")
            return await apply_all_matching(
                session,
                user_id=user.id,
                token=body.selection.token,
                action=body.action,
                reason=body.reason,
                secret=secret,
                settings=settings,
            )
    except UnknownJob as error:
        raise _not_found() from error
    except ReviewConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except SelectionFilterError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except TokenError as error:
        raise _token_http_error(error) from error
    except SelectionTooLarge as error:
        raise HTTPException(status_code=413, detail=str(error)) from error


@router.post("/api/jobs/undo", response_model=SelectionActionResult)
async def undo_action(
    request: Request,
    body: UndoRequest,
    response: Response,
    user: User = Depends(identity),
) -> SelectionActionResult:
    response.headers.update(_NO_STORE)
    _guard_request_size(request)
    secret = _token_secret(request)
    try:
        async with session_scope(user_id=user.id) as session:
            return await undo_selection(
                session,
                user_id=user.id,
                token=body.token,
                secret=secret,
            )
    except UndoConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except TokenError as error:
        raise _token_http_error(error) from error


@router.post("/api/companies/block", response_model=BlockResult)
async def block_company(
    request: Request,
    body: BlockRequest,
    response: Response,
    user: User = Depends(identity),
) -> BlockResult:
    response.headers.update(_NO_STORE)
    store = request.app.state.settings_store
    try:
        names = await set_company_block(
            store, user_id=user.id, company=body.company, blocked=body.blocked
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return BlockResult(blocked=body.blocked, blocked_companies=names)
