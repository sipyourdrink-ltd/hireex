"""Per-user job actions, archive, notes, history, and company blocks.

Every write lands on the caller's own ``user_job_states`` pivot or on the
caller's own settings document; the shared posting corpus is never mutated. A
state row is created on first action even when the posting has no score, so an
unscored job is actionable. One ``session_scope`` is one transaction: a bulk
call validates every posting before writing, and any failure rolls the whole
batch back.

``ActionResult`` is the stable boundary for this task: it returns the actual
prior state, the resulting state, and a nullable ``undo_token``. Task 18 owns
real selection and durable undo tokens and may fill that field without changing
the shape described here.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.settings_store import MAX_NAME_LENGTH, SettingsStore, UserSettings
from app.tables.jobs import JobPostingRow
from domain.job_query import listed_conditions
from domain.jobs import JobAction
from domain.undo import UndoConflict

Action = Literal[
    "next",
    "open",
    "saved",
    "applied",
    "interview",
    "offer",
    "rejected",
    "skipped",
]

MAX_REASON_LENGTH = 500
MAX_NOTE_LENGTH = 2000
MAX_BULK = 500

ACTION_STATES: dict[Action, JobAction] = {
    "next": "open",
    "open": "open",
    "saved": "saved",
    "applied": "applied",
    "interview": "interview",
    "offer": "offer",
    "rejected": "rejected",
    "skipped": "skipped",
}

_STATE_COLUMNS = "action, archived, note, reason, updated_at"
_READ_STATE_SQL = text(
    f"SELECT {_STATE_COLUMNS} FROM user_job_states "
    "WHERE user_id = :user_id AND posting_id = :posting_id"
)
_LOCK_STATE_SQL = text(
    f"SELECT {_STATE_COLUMNS} FROM user_job_states "
    "WHERE user_id = :user_id AND posting_id = :posting_id FOR UPDATE"
)
_WRITE_STATE_SQL = text(
    """
    INSERT INTO user_job_states
        (user_id, posting_id, action, archived, note, reason, updated_at)
    VALUES
        (:user_id, :posting_id, :action, :archived, :note, :reason, now())
    ON CONFLICT (user_id, posting_id) DO UPDATE SET
        action = EXCLUDED.action,
        archived = EXCLUDED.archived,
        note = EXCLUDED.note,
        reason = EXCLUDED.reason,
        updated_at = now()
    RETURNING action, archived, note, reason, updated_at
    """
)
_INSERT_EVENT_SQL = text(
    """
    INSERT INTO user_job_events
        (user_id, posting_id, previous_action, action, previous_archived,
         archived, reason, note)
    VALUES
        (:user_id, :posting_id, :previous_action, :action, :previous_archived,
         :archived, :reason, :note)
    RETURNING id, created_at
    """
)
_HISTORY_SQL = text(
    """
    SELECT id, previous_action, action, previous_archived, archived,
           reason, note, created_at
    FROM user_job_events
    WHERE user_id = :user_id AND posting_id = :posting_id
    ORDER BY id
    """
)
_ENSURE_STATE_SQL = text(
    """
    INSERT INTO user_job_states
        (user_id, posting_id, action, archived, updated_at)
    VALUES
        (:user_id, :posting_id, 'open', false, now())
    ON CONFLICT (user_id, posting_id) DO NOTHING
    RETURNING true
    """
)


class UnknownJob(LookupError):
    """The requested posting does not exist in the canonical corpus."""

    def __init__(self, posting_id: UUID) -> None:
        super().__init__(f"job {posting_id} does not exist")
        self.posting_id = posting_id


class ReviewedState(BaseModel):
    """A nullable revision distinguishes an unseen pivot from an existing application."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    updated_at: AwareDatetime | None
    expires_at: AwareDatetime


class ReviewConflict(RuntimeError):
    """The explicitly reviewed revision or its confirmation window no longer applies."""


class JobState(BaseModel):
    model_config = ConfigDict(frozen=True)

    action: JobAction
    archived: bool
    note: str | None
    reason: str | None
    updated_at: datetime | None


class ActionResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    previous: JobState
    current: JobState
    undo_token: str | None = None


class BulkItem(ActionResult):
    posting_id: UUID


class BulkActionResult(BaseModel):
    updated: int
    results: list[BulkItem]


class JobHistoryEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    previous_action: JobAction
    action: JobAction
    previous_archived: bool
    archived: bool
    reason: str | None
    note: str | None
    created_at: datetime


class JobHistory(BaseModel):
    events: list[JobHistoryEvent]


def _empty_state() -> JobState:
    return JobState(
        action="open",
        archived=False,
        note=None,
        reason=None,
        updated_at=None,
    )


def _state_from_row(row: Mapping[Any, Any]) -> JobState:
    return JobState(
        action=row["action"],
        archived=bool(row["archived"]),
        note=row["note"],
        reason=row["reason"],
        updated_at=row["updated_at"],
    )


async def _posting_exists(session: AsyncSession, posting_id: UUID) -> bool:
    found = await session.scalar(
        select(JobPostingRow.id).where(
            JobPostingRow.id == posting_id, *listed_conditions(JobPostingRow)
        )
    )
    return found is not None


async def _read_state(
    session: AsyncSession, user_id: UUID, posting_id: UUID, *, lock: bool
) -> JobState:
    statement = _LOCK_STATE_SQL if lock else _READ_STATE_SQL
    row = (
        await session.execute(
            statement, {"user_id": user_id, "posting_id": posting_id}
        )
    ).mappings().one_or_none()
    return _empty_state() if row is None else _state_from_row(row)


async def _write_state(
    session: AsyncSession, user_id: UUID, posting_id: UUID, state: JobState
) -> JobState:
    row = (
        await session.execute(
            _WRITE_STATE_SQL,
            {
                "user_id": user_id,
                "posting_id": posting_id,
                "action": state.action,
                "archived": state.archived,
                "note": state.note,
                "reason": state.reason,
            },
        )
    ).mappings().one()
    return _state_from_row(row)


async def _write_event(
    session: AsyncSession,
    user_id: UUID,
    posting_id: UUID,
    previous: JobState,
    current: JobState,
) -> None:
    await session.execute(
        _INSERT_EVENT_SQL,
        {
            "user_id": user_id,
            "posting_id": posting_id,
            "previous_action": previous.action,
            "action": current.action,
            "previous_archived": previous.archived,
            "archived": current.archived,
            "reason": current.reason,
            "note": current.note,
        },
    )


def _same_state(previous: JobState, current: JobState) -> bool:
    return (
        previous.action == current.action
        and previous.archived == current.archived
        and previous.note == current.note
        and previous.reason == current.reason
    )


async def _apply(
    session: AsyncSession,
    user_id: UUID,
    posting_id: UUID,
    *,
    action: JobAction | None = None,
    archived: bool | None = None,
    note: str | None = None,
    reason: str | None = None,
    replace_note: bool = False,
    replace_reason: bool = False,
    expected: ReviewedState | None = None,
) -> ActionResult:
    # A default pivot makes the following row lock stable: two concurrent first
    # actions both target an existing row, so the second waits and reads the
    # first committed state instead of a false "open". The insert is not audited.
    inserted = await session.execute(
        _ENSURE_STATE_SQL, {"user_id": user_id, "posting_id": posting_id}
    )
    previous = await _read_state(session, user_id, posting_id, lock=True)
    if expected is not None:
        # The INSERT and FOR UPDATE serialize concurrent first writes and subsequent edits.
        revision = None if inserted.scalar_one_or_none() else previous.updated_at
        if datetime.now(UTC) >= expected.expires_at:
            raise ReviewConflict("review_expired")
        if revision != expected.updated_at:
            raise ReviewConflict("review_record_changed")
    if replace_reason or reason is not None:
        next_reason = reason
    elif action is not None and action != previous.action:
        next_reason = None
    else:
        next_reason = previous.reason
    next_state = JobState(
        action=action if action is not None else previous.action,
        archived=archived if archived is not None else previous.archived,
        note=note if replace_note else previous.note,
        reason=next_reason,
        updated_at=previous.updated_at,
    )
    if _same_state(previous, next_state):
        return ActionResult(previous=previous, current=previous, undo_token=None)
    current = await _write_state(session, user_id, posting_id, next_state)
    await _write_event(session, user_id, posting_id, previous, current)
    return ActionResult(previous=previous, current=current, undo_token=None)


async def record_action(
    session: AsyncSession,
    *,
    user_id: UUID,
    posting_id: UUID,
    action: Action,
    reason: str | None = None,
    expected: ReviewedState | None = None,
) -> ActionResult:
    if not await _posting_exists(session, posting_id):
        raise UnknownJob(posting_id)
    return await _apply(
        session,
        user_id,
        posting_id,
        action=ACTION_STATES[action],
        reason=reason,
        expected=expected,
    )


async def record_archive(
    session: AsyncSession, *, user_id: UUID, posting_id: UUID, archived: bool
) -> ActionResult:
    if not await _posting_exists(session, posting_id):
        raise UnknownJob(posting_id)
    return await _apply(session, user_id, posting_id, archived=archived)


async def record_note(
    session: AsyncSession,
    *,
    user_id: UUID,
    posting_id: UUID,
    note: str | None,
    reason: str | None = None,
) -> ActionResult:
    if not await _posting_exists(session, posting_id):
        raise UnknownJob(posting_id)
    return await _apply(
        session,
        user_id,
        posting_id,
        note=note,
        reason=reason,
        replace_note=True,
    )


def _unique_ids(job_ids: Sequence[UUID]) -> list[UUID]:
    seen: set[UUID] = set()
    unique: list[UUID] = []
    for identifier in job_ids:
        if identifier not in seen:
            seen.add(identifier)
            unique.append(identifier)
    return unique


async def _require_all_exist(session: AsyncSession, job_ids: Sequence[UUID]) -> None:
    if not job_ids:
        return
    rows = await session.execute(
        select(JobPostingRow.id).where(
            JobPostingRow.id.in_(job_ids), *listed_conditions(JobPostingRow)
        )
    )
    existing = set(rows.scalars())
    for identifier in job_ids:
        if identifier not in existing:
            raise UnknownJob(identifier)


async def bulk_record_action(
    session: AsyncSession,
    *,
    user_id: UUID,
    job_ids: list[UUID],
    action: Action,
    reason: str | None = None,
) -> BulkActionResult:
    identifiers = _unique_ids(job_ids)
    identifiers.sort()
    await _require_all_exist(session, identifiers)
    results: list[BulkItem] = []
    for identifier in identifiers:
        result = await _apply(
            session,
            user_id,
            identifier,
            action=ACTION_STATES[action],
            reason=reason,
        )
        results.append(_bulk_item(identifier, result))
    changed = sum(1 for result in results if result.previous != result.current)
    return BulkActionResult(updated=changed, results=results)


async def bulk_record_archive(
    session: AsyncSession, *, user_id: UUID, job_ids: list[UUID], archived: bool
) -> BulkActionResult:
    identifiers = _unique_ids(job_ids)
    identifiers.sort()
    await _require_all_exist(session, identifiers)
    results: list[BulkItem] = []
    for identifier in identifiers:
        result = await _apply(session, user_id, identifier, archived=archived)
        results.append(_bulk_item(identifier, result))
    changed = sum(1 for result in results if result.previous != result.current)
    return BulkActionResult(updated=changed, results=results)


def _bulk_item(identifier: UUID, result: ActionResult) -> BulkItem:
    return BulkItem(
        posting_id=identifier,
        previous=result.previous,
        current=result.current,
        undo_token=result.undo_token,
    )


async def get_state(
    session: AsyncSession, *, user_id: UUID, posting_id: UUID
) -> JobState:
    if not await _posting_exists(session, posting_id):
        raise UnknownJob(posting_id)
    return await _read_state(session, user_id, posting_id, lock=False)


async def restore_job_state(
    session: AsyncSession,
    *,
    user_id: UUID,
    posting_id: UUID,
    previous: JobState,
    resulting: JobState,
) -> tuple[JobState, JobState, bool]:
    """Restore ``previous`` when the row still matches ``resulting``.

    The compare-and-restore runs on one locked row: an intervening change raises
    :class:`UndoConflict` instead of overwriting it, and a replay whose current
    state already equals ``previous`` is a no-op that writes no state or audit
    event. The return value is ``(state_before, state_after, changed)``.
    """

    unlocked = await _read_state(session, user_id, posting_id, lock=False)
    if unlocked.updated_at is None and _same_state(unlocked, previous):
        return unlocked, unlocked, False
    await session.execute(
        _ENSURE_STATE_SQL, {"user_id": user_id, "posting_id": posting_id}
    )
    before = await _read_state(session, user_id, posting_id, lock=True)
    if _same_state(before, previous):
        return before, before, False
    if not _same_state(before, resulting):
        raise UndoConflict(posting_id)
    restored = await _apply(
        session,
        user_id,
        posting_id,
        action=previous.action,
        archived=previous.archived,
        note=previous.note,
        reason=previous.reason,
        replace_note=True,
        replace_reason=True,
    )
    if not _same_state(restored.current, previous):
        raise UndoConflict(posting_id)
    return before, restored.current, not _same_state(before, restored.current)


async def get_history(
    session: AsyncSession, *, user_id: UUID, posting_id: UUID
) -> JobHistory:
    if not await _posting_exists(session, posting_id):
        raise UnknownJob(posting_id)
    rows = (
        await session.execute(
            _HISTORY_SQL, {"user_id": user_id, "posting_id": posting_id}
        )
    ).mappings().all()
    return JobHistory(
        events=[
            JobHistoryEvent(
                id=row["id"],
                previous_action=row["previous_action"],
                action=row["action"],
                previous_archived=bool(row["previous_archived"]),
                archived=bool(row["archived"]),
                reason=row["reason"],
                note=row["note"],
                created_at=row["created_at"],
            )
            for row in rows
        ]
    )


def _company_key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def clean_company(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("company must be a string")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("company must not contain control characters")
    company = " ".join(unicodedata.normalize("NFKC", value).split())
    if not company:
        raise ValueError("company must not be empty")
    if len(company) > MAX_NAME_LENGTH:
        raise ValueError(f"company must be at most {MAX_NAME_LENGTH} characters")
    return company


async def set_company_block(
    store: SettingsStore, *, user_id: UUID, company: str, blocked: bool
) -> list[str]:
    """Add or remove one company from the caller's own ``blocked_companies``.

    This is the same settings key the job query uses to exclude a company, so
    blocking is one per-user mechanism rather than a second global filter. The
    settings store performs the read-merge-write under its per-user advisory
    lock.
    """

    candidate = clean_company(company)
    candidate_key = _company_key(candidate)

    def merged(settings: UserSettings) -> UserSettings:
        current = list(settings.blocked_companies)
        kept = [entry for entry in current if _company_key(entry) != candidate_key]
        # The job query compares ``lower(company)`` against this document, so the
        # persisted entry is the same normalized key that comparison expects.
        names = kept if not blocked else [*kept, candidate_key]
        document = settings.model_dump(mode="python")
        document["blocked_companies"] = names
        return UserSettings.model_validate(document)

    updated = await store.mutate(user_id, merged)
    return list(updated.blocked_companies)


__all__ = [
    "ACTION_STATES",
    "Action",
    "ActionResult",
    "BulkActionResult",
    "BulkItem",
    "JobHistory",
    "JobHistoryEvent",
    "JobState",
    "MAX_BULK",
    "MAX_NOTE_LENGTH",
    "MAX_REASON_LENGTH",
    "UnknownJob",
    "bulk_record_action",
    "bulk_record_archive",
    "clean_company",
    "get_history",
    "get_state",
    "record_action",
    "record_archive",
    "record_note",
    "restore_job_state",
    "set_company_block",
]
