"""Routes for structured posting fields, verbatim evidence, corrections, and re-runs."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import DBDep
from api.deps import auth as auth_deps
from api.deps.auth import CurrentUser
from core.db.models import User
from core.discovery.limits import (
    AttemptLimitExceededError,
    AttemptLimits,
    LimitTracker,
)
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


async def _fallback_forbid_llm_during_impersonation(user: CurrentUser) -> User:
    """Block LLM-spending actions when an operator is impersonating a user."""
    if getattr(user, "_real_user", None) is not None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "LLM actions are disabled while impersonating another user.",
        )
    return user


forbid_llm_during_impersonation = getattr(
    auth_deps,
    "forbid_llm_during_impersonation",
    _fallback_forbid_llm_during_impersonation,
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


class RerunAllIn(BaseModel):
    max_postings: int = Field(default=25, ge=1, le=100)
    max_duration_seconds: int = Field(default=60, ge=5, le=300)
    max_model_tokens: int = Field(default=50_000, ge=100, le=500_000)


class RerunAllOut(BaseModel):
    processed: int
    failed: int
    unprocessed_limit: int = 0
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


async def _lookup_job_listing_text(
    session: AsyncSession,
    posting_id: int,
) -> tuple[bool, str | None]:
    """Check ``job_listings`` if the table exists.

    Returns ``(table_exists, stored_description_or_none)``. When ``table_exists``
    is True and the row is absent, returns ``(True, None)``. When the table does
    not exist in minimal offline schemas, returns ``(False, None)``.
    """
    try:
        async with session.begin_nested():
            row = (
                await session.execute(
                    text(
                        "SELECT role_description FROM job_listings WHERE id = :pid"
                    ),
                    {"pid": posting_id},
                )
            ).first()
            if row is None:
                return True, None
            return True, str(row[0] or "")
    except Exception:
        return False, None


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
    existing = await get_posting_fields(
        session,
        user_id=current_user.id,
        posting_id=posting_id,
    )
    listings_exist, stored_text = await _lookup_job_listing_text(session, posting_id)
    if listings_exist and stored_text is None and existing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job posting not found.")

    submitted = body.model_dump(exclude_unset=True)
    client_text = str(submitted.pop("posting_text", "") or "")
    effective_text = stored_text if stored_text else client_text
    record = await apply_user_correction(
        session,
        user_id=current_user.id,
        posting_id=posting_id,
        corrections=submitted,
        posting_text=effective_text,
    )
    await session.commit()
    return _serialize_record(record)


@router.post(
    "/{posting_id}/rerun",
    response_model=PostingFieldsOut,
    dependencies=[Depends(forbid_llm_during_impersonation)],
)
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
    listings_exist, stored_text = await _lookup_job_listing_text(session, posting_id)
    if listings_exist and stored_text is None and existing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job posting not found.")

    raw_text = (
        (stored_text if stored_text else None)
        or (existing.raw_text_snapshot if existing and existing.raw_text_snapshot else None)
        or (body.posting_text if body and body.posting_text else None)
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


@router.post(
    "/rerun-all",
    response_model=RerunAllOut,
    dependencies=[Depends(forbid_llm_during_impersonation)],
)
async def rerun_all_postings(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
    body: RerunAllIn | None = None,
) -> RerunAllOut:
    """Explicitly re-run field structuring across the user's postings within safe bounds."""
    opts = body or RerunAllIn()
    selection = resolve_user_model_selection(current_user.id)
    records = (await list_user_posting_fields(session, user_id=current_user.id))[
        : opts.max_postings
    ]
    if not selection.is_configured:
        for rec in records:
            rec.status = StructuringStatus.NO_MODEL.value
            rec.status_message = NO_MODEL_EXPLANATION
        await session.commit()
        return RerunAllOut(
            processed=0,
            failed=0,
            unprocessed_limit=0,
            no_model=True,
            message=NO_MODEL_EXPLANATION,
        )

    tracker = LimitTracker(
        AttemptLimits(
            max_duration_seconds=opts.max_duration_seconds,
            max_network_requests=opts.max_postings,
            max_model_tokens=opts.max_model_tokens,
        )
    )

    processed = 0
    failed = 0
    unprocessed_limit = 0
    limit_reached = False

    for rec in records:
        if limit_reached:
            rec.status = StructuringStatus.UNPROCESSED_LIMIT.value
            rec.status_message = "Left unprocessed because this re-run batch reached its limit."
            unprocessed_limit += 1
            continue
        try:
            updated = await structure_single_posting(
                session,
                user_id=current_user.id,
                posting_id=rec.posting_id,
                posting_text=rec.raw_text_snapshot,
                model_selection=selection,
                model_caller=_model_caller,
                tracker=tracker,
                force_rerun=True,
            )
            if updated.status == StructuringStatus.STRUCTURED.value:
                processed += 1
                if updated.tokens_used > 0:
                    tracker.record_model_tokens(updated.tokens_used)
            elif updated.status == StructuringStatus.FAILED.value:
                failed += 1
        except AttemptLimitExceededError:
            limit_reached = True
            if rec.status != StructuringStatus.STRUCTURED.value:
                rec.status = StructuringStatus.UNPROCESSED_LIMIT.value
                rec.status_message = (
                    "Left unprocessed because this re-run batch reached its limit."
                )
                unprocessed_limit += 1

    await session.commit()
    return RerunAllOut(
        processed=processed,
        failed=failed,
        unprocessed_limit=unprocessed_limit,
        no_model=False,
        message=(
            f"Re-structured {processed} posting(s) "
            f"({failed} failed, {unprocessed_limit} left unprocessed by limit)."
        ),
    )


__all__ = ["forbid_llm_during_impersonation", "router"]
