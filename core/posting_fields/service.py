"""Posting-text structuring service: grounding, overrides, single-pass, limits, and eval."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import re
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.discovery.executor import EventLogger, PostIngestHook, SessionFactory
from core.discovery.limits import AttemptLimitExceededError, LimitTracker
from core.discovery.models import EventLevel
from core.posting_fields.model_client import (
    SYSTEM_PROMPT,
    ModelCallRequest,
    PostingModelCaller,
    UserModelSelection,
    invoke_user_model,
    resolve_user_model_selection,
)
from core.posting_fields.models import (
    STRUCTURED_FIELD_NAMES,
    PostingFieldRecord,
    StructuringStatus,
)

_VALID_WORK_TYPES: frozenset[str] = frozenset({"remote", "hybrid", "onsite", "unknown"})
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

NO_MODEL_EXPLANATION = (
    "No AI model is configured. The posting remains usable with its raw text, "
    "and structured fields stay unknown until you enable a local model or add "
    "your own API key in Sources & AI."
)


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _excerpt_in_posting(excerpt: str, posting_text: str) -> bool:
    clean_excerpt = _normalize_text(excerpt)
    if not clean_excerpt:
        return False
    return clean_excerpt in _normalize_text(posting_text)


def _coerce_field_value(field_name: str, value: Any) -> Any:
    if value is None:
        return None
    if field_name in ("role_title", "company_title", "role_location"):
        cleaned = str(value).strip()
        return cleaned or None
    if field_name == "work_type":
        cleaned = str(value).strip().lower()
        return cleaned if cleaned in _VALID_WORK_TYPES and cleaned != "unknown" else None
    if field_name in ("salary_min", "salary_max"):
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        return int(num) if num.is_integer() and num > 0 else (num if num > 0 else None)
    if field_name == "salary_currency":
        code = str(value).strip().upper()
        return code if _CURRENCY_RE.match(code) else None
    if field_name == "keywords_extracted":
        if not isinstance(value, list):
            return None
        cleaned_list = [str(item).strip() for item in value if str(item).strip()]
        return cleaned_list or None
    return None


def validate_and_ground_extraction(
    raw_fields: dict[str, Any],
    raw_evidence: dict[str, str],
    posting_text: str,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Keep only fields supported by a verbatim excerpt inside ``posting_text``.

    Structurally enforces Spec item 2 ("Never invent"): any field whose
    supporting excerpt is missing or does not appear in ``posting_text`` is
    left unknown (``None``).
    """
    grounded_fields: dict[str, Any] = dict.fromkeys(STRUCTURED_FIELD_NAMES, None)
    grounded_evidence: dict[str, str] = {}

    for name in STRUCTURED_FIELD_NAMES:
        coerced = _coerce_field_value(name, raw_fields.get(name))
        if coerced is None:
            continue
        excerpt = str(raw_evidence.get(name) or "").strip()
        if not _excerpt_in_posting(excerpt, posting_text):
            continue
        grounded_fields[name] = coerced
        grounded_evidence[name] = excerpt[:300]

    # Guard against inverted salary range.
    smin = grounded_fields.get("salary_min")
    smax = grounded_fields.get("salary_max")
    if smin is not None and smax is not None and smin > smax:
        grounded_fields["salary_min"] = None
        grounded_fields["salary_max"] = None
        grounded_evidence.pop("salary_min", None)
        grounded_evidence.pop("salary_max", None)

    return grounded_fields, grounded_evidence


def merge_effective_fields(
    extracted_fields: dict[str, Any],
    user_overrides: dict[str, Any],
) -> dict[str, Any]:
    """Return effective fields where the person's correction always wins (Item 4)."""
    return {
        name: (
            user_overrides[name]
            if name in user_overrides
            else extracted_fields.get(name)
        )
        for name in STRUCTURED_FIELD_NAMES
    }


async def _get_or_create_record(
    session: AsyncSession,
    user_id: UUID,
    posting_id: int,
    posting_text: str,
) -> PostingFieldRecord:
    stmt = select(PostingFieldRecord).where(
        PostingFieldRecord.user_id == user_id,
        PostingFieldRecord.posting_id == posting_id,
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        row = PostingFieldRecord(
            user_id=user_id,
            posting_id=posting_id,
            raw_text_snapshot=posting_text,
            extracted_fields_json=dict.fromkeys(STRUCTURED_FIELD_NAMES, None),
            evidence_json={},
            user_overrides_json={},
        )
        session.add(row)
        await session.flush()
    elif posting_text:
        row.raw_text_snapshot = posting_text
    return row


async def structure_single_posting(
    session: AsyncSession,
    *,
    user_id: UUID,
    posting_id: int,
    posting_text: str,
    model_selection: UserModelSelection | None = None,
    model_caller: PostingModelCaller = invoke_user_model,
    tracker: LimitTracker | None = None,
    force_rerun: bool = False,
    log_event: EventLogger | None = None,
) -> PostingFieldRecord:
    """Structure one posting's text into backend fields while honoring all invariants."""
    record = await _get_or_create_record(session, user_id, posting_id, posting_text)

    # Item 5: each posting is processed once unless explicitly asked to re-run.
    if not force_rerun and record.status == StructuringStatus.STRUCTURED.value:
        return record

    selection = model_selection or resolve_user_model_selection(user_id)
    now = datetime.now(UTC)

    # Item 3: no model configured -> posting stays usable with raw text; fields stay unknown.
    if not selection.is_configured:
        record.status = StructuringStatus.NO_MODEL.value
        record.status_message = NO_MODEL_EXPLANATION
        record.extracted_fields_json = dict.fromkeys(STRUCTURED_FIELD_NAMES, None)
        record.evidence_json = {}
        record.updated_at = now
        await session.flush()
        return record

    # Item 6: verify discovery attempt bounds before calling the model.
    if tracker is not None:
        try:
            tracker.check_all()
        except AttemptLimitExceededError:
            record.status = StructuringStatus.UNPROCESSED_LIMIT.value
            record.status_message = (
                "Left unprocessed because the discovery attempt reached its limit."
            )
            record.updated_at = now
            await session.flush()
            raise

    # Item 7: send ONLY the posting's own text.
    request = ModelCallRequest(
        model=selection.model,
        system_prompt=SYSTEM_PROMPT,
        posting_text=posting_text,
    )

    try:
        response = await model_caller(selection, request)
    except Exception as exc:
        # Item 8: calm, contained failure; log event and do not abort siblings.
        err_msg = f"Could not structure posting {posting_id}: {type(exc).__name__}."
        record.status = StructuringStatus.FAILED.value
        record.status_message = err_msg
        record.updated_at = now
        await session.flush()
        if log_event is not None:
            await log_event(EventLevel.ERROR, err_msg)
        return record

    grounded_fields, grounded_evidence = validate_and_ground_extraction(
        response.fields,
        response.evidence,
        posting_text,
    )

    # Item 4: user_overrides_json is untouched; effective read always lets user win.
    record.extracted_fields_json = grounded_fields
    record.evidence_json = grounded_evidence
    record.model_used = response.model_used or selection.model
    record.tokens_used = int(response.tokens_used)
    record.status = StructuringStatus.STRUCTURED.value
    record.status_message = None
    record.processed_at = now
    record.updated_at = now
    await session.flush()

    return record


async def structure_postings_batch(
    session_factory: SessionFactory,
    *,
    user_id: UUID,
    postings: list[tuple[int, str]],
    model_selection: UserModelSelection | None = None,
    model_caller: PostingModelCaller = invoke_user_model,
    tracker: LimitTracker | None = None,
    force_rerun: bool = False,
    log_event: EventLogger | None = None,
) -> list[PostingFieldRecord]:
    """Process a batch of ``(posting_id, raw_text)`` items with limit & failure containment."""
    results: list[PostingFieldRecord] = []
    limit_exc: AttemptLimitExceededError | None = None

    for idx, (posting_id, posting_text) in enumerate(postings):
        if limit_exc is not None:
            # Mark all remaining postings explicitly as unprocessed due to limit (Item 6).
            async with session_factory() as session:
                rec = await _get_or_create_record(
                    session, user_id, posting_id, posting_text
                )
                rec.status = StructuringStatus.UNPROCESSED_LIMIT.value
                rec.status_message = (
                    "Left unprocessed because the discovery attempt reached its limit."
                )
                rec.updated_at = datetime.now(UTC)
                await session.commit()
                results.append(rec)
            continue

        try:
            async with session_factory() as session:
                rec = await structure_single_posting(
                    session,
                    user_id=user_id,
                    posting_id=posting_id,
                    posting_text=posting_text,
                    model_selection=model_selection,
                    model_caller=model_caller,
                    tracker=tracker,
                    force_rerun=force_rerun,
                    log_event=log_event,
                )
                await session.commit()
                results.append(rec)
            # Charge token usage AFTER committing this posting so the completed
            # posting stays persisted while subsequent postings are marked
            # unprocessed_limit when the token limit is reached.
            if (
                tracker is not None
                and rec.status == StructuringStatus.STRUCTURED.value
                and rec.tokens_used > 0
            ):
                tracker.record_model_tokens(rec.tokens_used)
        except AttemptLimitExceededError as exc:
            limit_exc = exc
            # If the posting itself wasn't yet structured (pre-check hit), mark it now.
            if len(results) <= idx:
                async with session_factory() as session:
                    rec = await _get_or_create_record(
                        session, user_id, posting_id, posting_text
                    )
                    rec.status = StructuringStatus.UNPROCESSED_LIMIT.value
                    rec.status_message = (
                        "Left unprocessed because the discovery attempt reached its limit."
                    )
                    rec.updated_at = datetime.now(UTC)
                    await session.commit()
                    results.append(rec)

    if limit_exc is not None:
        raise limit_exc
    return results


def make_discovery_post_ingest_hook(
    session_factory: SessionFactory,
    *,
    model_selection_resolver: Callable[[UUID], UserModelSelection] | None = None,
    model_caller: PostingModelCaller | None = None,
) -> PostIngestHook:
    """Build a Part A ``post_ingest_hook`` that structures newly ingested postings."""

    async def _hook(
        user_id: UUID,
        listings: list[Any],
        tracker: LimitTracker,
        log_event: EventLogger,
    ) -> None:
        pairs: list[tuple[int, str]] = []
        for idx, item in enumerate(listings, start=1):
            pid = getattr(item, "id", None)
            if pid is None:
                ext = getattr(item, "external_id", str(idx))
                pid = abs(hash(str(ext))) % 1_000_000_000
            raw_text = str(
                getattr(item, "role_description", "")
                or getattr(item, "description", "")
                or ""
            )
            pairs.append((int(pid), raw_text))
        selection = (
            model_selection_resolver(user_id)
            if model_selection_resolver is not None
            else resolve_user_model_selection(user_id)
        )
        caller = model_caller if model_caller is not None else invoke_user_model
        await structure_postings_batch(
            session_factory,
            user_id=user_id,
            postings=pairs,
            model_selection=selection,
            model_caller=caller,
            tracker=tracker,
            force_rerun=False,
            log_event=log_event,
        )

    return _hook


async def apply_user_correction(
    session: AsyncSession,
    *,
    user_id: UUID,
    posting_id: int,
    corrections: dict[str, Any],
    posting_text: str = "",
) -> PostingFieldRecord:
    """Persist user corrections so they win immediately and survive future re-runs."""
    record = await _get_or_create_record(session, user_id, posting_id, posting_text)
    updated_overrides = {
        **(record.user_overrides_json or {}),
        **{
            key: val
            for key, val in corrections.items()
            if key in STRUCTURED_FIELD_NAMES
        },
    }
    record.user_overrides_json = updated_overrides
    record.updated_at = datetime.now(UTC)
    await session.flush()
    return record


async def get_posting_fields(
    session: AsyncSession,
    *,
    user_id: UUID,
    posting_id: int,
) -> PostingFieldRecord | None:
    stmt = select(PostingFieldRecord).where(
        PostingFieldRecord.user_id == user_id,
        PostingFieldRecord.posting_id == posting_id,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_user_posting_fields(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> list[PostingFieldRecord]:
    stmt = select(PostingFieldRecord).where(
        PostingFieldRecord.user_id == user_id,
    )
    return list((await session.execute(stmt)).scalars().all())


@dataclass(frozen=True, slots=True)
class ExtractionAccuracyReport:
    """Evaluation report over a synthetic fixture set of postings."""

    total_fields: int
    correct_count: int
    unknown_count: int
    wrong_count: int
    correct_share: float
    unknown_share: float
    wrong_share: float


def _values_match(predicted: Any, expected: Any) -> bool:
    if isinstance(expected, list) and isinstance(predicted, list):
        return {str(x).lower() for x in predicted} == {
            str(x).lower() for x in expected
        }
    if isinstance(expected, str) and isinstance(predicted, str):
        return predicted.strip().lower() == expected.strip().lower()
    return bool(predicted == expected)


def evaluate_fixture_accuracy(
    predictions: list[dict[str, Any]],
    expected_rows: list[dict[str, Any]],
) -> ExtractionAccuracyReport:
    """Compute share of fields filled correctly, left unknown, and filled wrongly."""
    total = 0
    correct = 0
    unknown = 0
    wrong = 0
    for pred, exp in zip(predictions, expected_rows, strict=True):
        for field_name in STRUCTURED_FIELD_NAMES:
            total += 1
            p_val = pred.get(field_name)
            e_val = exp.get(field_name)
            if p_val is None and e_val is None:
                correct += 1
            elif p_val is None and e_val is not None:
                unknown += 1
            elif e_val is None and p_val is not None:
                wrong += 1
            elif _values_match(p_val, e_val):
                correct += 1
            else:
                wrong += 1

    denom = max(1, total)
    return ExtractionAccuracyReport(
        total_fields=total,
        correct_count=correct,
        unknown_count=unknown,
        wrong_count=wrong,
        correct_share=round(correct / denom, 4),
        unknown_share=round(unknown / denom, 4),
        wrong_share=round(wrong / denom, 4),
    )
