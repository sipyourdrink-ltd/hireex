"""Routes for structured posting fields, verbatim evidence, corrections, and re-runs."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import DBDep
from api.deps.auth import CurrentUser
from core.posting_fields.model_client import (
    PostingModelCaller,
    invoke_user_model,
    resolve_user_model_selection,
)
from core.posting_fields.models import (
    STRUCTURED_FIELD_NAMES,
    PostingFieldRecord,
    StructuringStatus,
)
from core.posting_fields.service import (
    NO_MODEL_EXPLANATION,
    apply_user_correction,
    get_posting_fields,
    list_user_posting_fields,
    merge_effective_fields,
    structure_single_posting,
)

router = APIRouter(prefix="/posting-fields", tags=["posting-fields"])

# Injectable model caller (overridden in offline unit tests).
_model_caller: PostingModelCaller = invoke_user_model


class PostingFieldsOut(BaseModel):
    posting_id: int
    status: str
    status_message: str | None = None
    fields: dict[str, Any]
    evidence: dict[str, str]
    user_overridden_fields: list[str]
    model_used: str | None = None
    tokens_used: int = 0
    processed_at: datetime | None = None


class PostingFieldCorrectionIn(BaseModel):
    role_title: str | None = None
    company_title: str | None = None
    role_location: str | None = None
    work_type: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    keywords_extracted: list[str] | None = None
    posting_text: str | None = Field(default=None)


class RerunOneIn(BaseModel):
    posting_text: str | None = None


class RerunAllOut(BaseModel):
    processed: int
    failed: int
    no_model: bool
    message: str


def _serialize_record(record: PostingFieldRecord) -> PostingFieldsOut:
    overrides = dict(record.user_overrides_json or {})
    effective = merge_effective_fields(record.extracted_fields_json or {}, overrides)
    return PostingFieldsOut(
        posting_id=record.posting_id,
        status=record.status,
        status_message=record.status_message,
        fields=effective,
        evidence=dict(record.evidence_json or {}),
        user_overridden_fields=sorted(overrides.keys()),
        model_used=record.model_used,
        tokens_used=record.tokens_used,
        processed_at=record.processed_at,
    )


@router.get("/{posting_id}", response_model=PostingFieldsOut)
async def read_posting_fields(
    posting_id: int,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> PostingFieldsOut:
    """Return structured fields, verbatim evidence excerpts, and override status."""
    record = await get_posting_fields(
        session,
        user_id=current_user.id,
        posting_id=posting_id,
    )
    if record is not None:
        return _serialize_record(record)

    selection = resolve_user_model_selection(current_user.id)
    if not selection.is_configured:
        return PostingFieldsOut(
            posting_id=posting_id,
            status=StructuringStatus.NO_MODEL.value,
            status_message=NO_MODEL_EXPLANATION,
            fields=dict.fromkeys(STRUCTURED_FIELD_NAMES, None),
            evidence={},
            user_overridden_fields=[],
        )
    return PostingFieldsOut(
        posting_id=posting_id,
        status=StructuringStatus.PENDING.value,
        status_message="Not structured yet. Request a re-run or wait for the next discovery attempt.",
        fields=dict.fromkeys(STRUCTURED_FIELD_NAMES, None),
        evidence={},
        user_overridden_fields=[],
    )


@router.patch("/{posting_id}", response_model=PostingFieldsOut)
async def patch_posting_fields(
    posting_id: int,
    body: PostingFieldCorrectionIn,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> PostingFieldsOut:
    """Save the user's manual field corrections; later runs never overwrite them."""
    submitted = body.model_dump(exclude_unset=True)
    posting_text = str(submitted.pop("posting_text", "") or "")
    record = await apply_user_correction(
        session,
        user_id=current_user.id,
        posting_id=posting_id,
        corrections=submitted,
        posting_text=posting_text,
    )
    await session.commit()
    return _serialize_record(record)


@router.post("/{posting_id}/rerun", response_model=PostingFieldsOut)
async def rerun_one_posting(
    posting_id: int,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
    body: RerunOneIn | None = None,
) -> PostingFieldsOut:
    """Explicitly re-run field structuring for one posting, preserving user edits."""
    existing = await get_posting_fields(
        session,
        user_id=current_user.id,
        posting_id=posting_id,
    )
    raw_text = (
        (body.posting_text if body and body.posting_text else None)
        or (existing.raw_text_snapshot if existing else None)
    )
    if not raw_text:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "No posting text found for this posting.",
        )

    record = await structure_single_posting(
        session,
        user_id=current_user.id,
        posting_id=posting_id,
        posting_text=raw_text,
        model_caller=_model_caller,
        force_rerun=True,
    )
    await session.commit()
    return _serialize_record(record)


@router.post("/rerun-all", response_model=RerunAllOut)
async def rerun_all_postings(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> RerunAllOut:
    """Explicitly re-run field structuring across all of the user's postings."""
    selection = resolve_user_model_selection(current_user.id)
    records = await list_user_posting_fields(session, user_id=current_user.id)
    if not selection.is_configured:
        for rec in records:
            rec.status = StructuringStatus.NO_MODEL.value
            rec.status_message = NO_MODEL_EXPLANATION
        await session.commit()
        return RerunAllOut(
            processed=0,
            failed=0,
            no_model=True,
            message=NO_MODEL_EXPLANATION,
        )

    processed = 0
    failed = 0
    for rec in records:
        updated = await structure_single_posting(
            session,
            user_id=current_user.id,
            posting_id=rec.posting_id,
            posting_text=rec.raw_text_snapshot,
            model_selection=selection,
            model_caller=_model_caller,
            force_rerun=True,
        )
        if updated.status == StructuringStatus.STRUCTURED.value:
            processed += 1
        elif updated.status == StructuringStatus.FAILED.value:
            failed += 1
    await session.commit()
    return RerunAllOut(
        processed=processed,
        failed=failed,
        no_model=False,
        message=f"Re-structured {processed} posting(s) ({failed} failed).",
    )


__all__ = ["router"]
