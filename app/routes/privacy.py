"""The caller's own privacy controls: export, typed deletion, and feedback.

Every route resolves the request identity first and passes only that identity to
the service, so a caller cannot read or delete another user's rows or files.
Responses are ``no-store``; the export is offered as a downloadable JSON
document and never includes model API keys or CV bytes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.auth import identity
from app.demo import require_not_demo
from app.profile_store import ProfileStore
from app.services.privacy import (
    DELETE_CONFIRMATION,
    DeletionResult,
    FeedbackRequest,
    FeedbackResult,
    PrivacyService,
    UnknownFeedbackJob,
)
from app.settings_store import SettingsStore
from app.tables.identity import User

router = APIRouter()


class DeletionBody(BaseModel):
    confirm: str


def _service(request: Request) -> PrivacyService:
    settings_store: SettingsStore = request.app.state.settings_store
    profile_store: ProfileStore = request.app.state.profile_store
    return PrivacyService(settings_store.data_dir, settings_store, profile_store)


@router.get("/api/privacy/export")
async def export_data(
    request: Request,
    user: User = Depends(identity),
) -> JSONResponse:
    document: dict[str, Any] = await _service(request).export(user.id)
    filename = f"hireex-export-{datetime.now(UTC).date().isoformat()}.json"
    return JSONResponse(
        document,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.delete("/api/privacy/account", response_model=DeletionResult)
async def delete_account(
    body: DeletionBody,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> DeletionResult:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    if body.confirm != DELETE_CONFIRMATION:
        raise HTTPException(
            status_code=400,
            detail=f"type {DELETE_CONFIRMATION!r} to confirm deletion",
            headers={"Cache-Control": "no-store"},
        )
    return await _service(request).delete(user.id, confirm=body.confirm)


@router.post("/api/privacy/feedback", response_model=FeedbackResult)
async def create_feedback(
    body: FeedbackRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> FeedbackResult:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await _service(request).add_feedback(user.id, body)
    except UnknownFeedbackJob:
        raise HTTPException(
            status_code=404,
            detail="Job not found",
            headers={"Cache-Control": "no-store"},
        ) from None


@router.get("/api/privacy/feedback")
async def list_feedback(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> list[dict[str, Any]]:
    response.headers["Cache-Control"] = "no-store"
    return await _service(request).feedback(user.id)


__all__ = ["router"]
