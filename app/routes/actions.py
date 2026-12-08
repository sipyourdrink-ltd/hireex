"""Per-user job action, archive, note, history, and company-block endpoints.

Every mutation is scoped to the caller: it writes only that user's
``user_job_states`` row, audit event, or ``blocked_companies`` setting. The
shared posting corpus is read, never changed. Bulk actions validate the whole
request before writing and run in one transaction, so a rejected batch leaves
no partial state. An unknown posting is ``404``.
"""

from __future__ import annotations

from typing import Annotated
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
from app.tables.identity import User

router = APIRouter()

_NO_STORE = {"Cache-Control": "no-store"}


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


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Job not found")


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
