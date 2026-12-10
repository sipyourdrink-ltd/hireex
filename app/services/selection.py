"""All-matching selection resolution and durable, stateless undo.

The selection token created here binds a normalized :class:`JobFilter` to the
caller and an expiry; it never carries a client-supplied blocklist. At apply
time the filter is revalidated, the caller's current ``blocked_companies`` is
read from :class:`SettingsStore`, and every matching id is collected through the
Task 16 query semantics regardless of the client's page or page-size. More than
500 matching rows are rejected before the first write.

An undo token records the complete prior and resulting per-user states, so it
survives a process restart. Restoring compares the locked current row against
those two recorded states: already-restored is a no-op, an intervening change is
a conflict, and only the expected resulting state is rewritten.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.actions import (
    ACTION_STATES,
    MAX_BULK,
    Action,
    BulkItem,
    JobState,
    ReviewedState,
    bulk_record_action,
    record_action,
    restore_job_state,
)
from app.settings_store import UserSettings
from domain.job_query import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    JobFilter,
    query_jobs,
)
from domain.undo import (
    SelectionToken,
    TokenError,
    UndoState,
    UndoToken,
    decode_selection_token,
    decode_undo_token,
    encode_selection_token,
    encode_undo_token,
)

SELECTION_TTL = timedelta(minutes=15)
UNDO_TTL = timedelta(minutes=30)
_FORBIDDEN_FILTER_KEYS = frozenset({"blocked_companies"})


class SelectionFilterError(ValueError):
    """The caller supplied an invalid or disallowed selection filter."""


class SelectionTooLarge(RuntimeError):
    """The filter matches more rows than the bulk safety limit permits."""

    def __init__(self, total: int) -> None:
        super().__init__(
            f"selection matches {total} jobs; at most {MAX_BULK} may be changed at once"
        )
        self.total = total


class SelectionState(JobState):
    """One full per-user state plus the posting id it belongs to."""

    posting_id: UUID


class SelectionActionResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    previous: list[SelectionState]
    current: list[SelectionState]
    undo_token: str | None
    affected: int


def normalize_selection_filter(raw: Mapping[str, Any]) -> JobFilter:
    """Validate the public filter fields and drop client page boundaries.

    ``blocked_companies`` is deliberately refused: the effective blocklist is
    read from the caller's settings on every selection request instead.
    """

    if not isinstance(raw, Mapping):
        raise SelectionFilterError("filter must be an object")
    forbidden = _FORBIDDEN_FILTER_KEYS.intersection(raw)
    if forbidden:
        raise SelectionFilterError(
            f"{sorted(forbidden)[0]} may not be supplied in a selection filter"
        )
    try:
        parsed = JobFilter.model_validate(dict(raw))
    except ValidationError as error:
        details = "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'filter'}: {item['msg']}"
            for item in error.errors(include_url=False)
        )
        raise SelectionFilterError(details or "invalid selection filter") from None
    return parsed.model_copy(update={"page": 1, "page_size": DEFAULT_PAGE_SIZE})


def mint_selection_token(
    secret: str,
    *,
    user_id: UUID,
    filter: JobFilter,
    now: datetime | None = None,
) -> tuple[str, datetime]:
    """Sign a normalized filter for one user; return the token and its expiry."""

    expiry = (now or datetime.now(UTC)) + SELECTION_TTL
    payload = SelectionToken(
        filters=filter.model_dump(mode="json", exclude={"blocked_companies"}),
        expires_at=expiry,
        user_id=user_id,
    )
    return encode_selection_token(secret, payload), expiry


async def resolve_matching_ids(
    session: AsyncSession, *, user_id: UUID, filter: JobFilter
) -> list[UUID]:
    """Collect every matching id across pages, or refuse an oversized selection."""

    bounded = filter.model_copy(update={"page": 1, "page_size": MAX_PAGE_SIZE})
    first = await query_jobs(session, user_id=user_id, filter=bounded)
    if first.total > MAX_BULK:
        raise SelectionTooLarge(first.total)
    found: set[UUID] = {item.id for item in first.items}
    pages = (first.total + MAX_PAGE_SIZE - 1) // MAX_PAGE_SIZE
    for number in range(2, pages + 1):
        page = await query_jobs(
            session,
            user_id=user_id,
            filter=bounded.model_copy(update={"page": number}),
        )
        found.update(item.id for item in page.items)
    return sorted(found)


def _entry(item: BulkItem, state: JobState) -> SelectionState:
    return SelectionState(posting_id=item.posting_id, **state.model_dump())


def _undo_state(item: BulkItem, state: JobState) -> UndoState:
    return UndoState(
        posting_id=item.posting_id,
        action=state.action,
        archived=state.archived,
        note=state.note,
        reason=state.reason,
        updated_at=state.updated_at,
    )


def _mint_undo_token(
    secret: str,
    *,
    user_id: UUID,
    action: Action,
    results: Sequence[BulkItem],
    now: datetime | None,
) -> str | None:
    if not results:
        return None
    expiry = (now or datetime.now(UTC)) + UNDO_TTL
    token = UndoToken(
        previous_states=[_undo_state(item, item.previous) for item in results],
        resulting_states=[_undo_state(item, item.current) for item in results],
        expires_at=expiry,
        user_id=user_id,
        action=ACTION_STATES[action],
    )
    return encode_undo_token(secret, token)


def _result(
    results: Sequence[BulkItem],
    *,
    secret: str,
    user_id: UUID,
    action: Action,
    now: datetime | None,
) -> SelectionActionResult:
    return SelectionActionResult(
        previous=[_entry(item, item.previous) for item in results],
        current=[_entry(item, item.current) for item in results],
        undo_token=_mint_undo_token(
            secret, user_id=user_id, action=action, results=results, now=now
        ),
        affected=sum(1 for item in results if item.previous != item.current),
    )


async def apply_ids(
    session: AsyncSession,
    *,
    user_id: UUID,
    ids: Sequence[UUID],
    action: Action,
    reason: str | None,
    secret: str,
    now: datetime | None = None,
    expected: ReviewedState | None = None,
) -> SelectionActionResult:
    """Apply one action to explicit ids through the Task 17 bulk path."""

    if expected is not None:
        if len(ids) != 1:
            raise SelectionFilterError("A reviewed action requires exactly one posting")
        response = await record_action(
            session, user_id=user_id, posting_id=ids[0], action=action, reason=reason,
            expected=expected,
        )
        item = BulkItem(posting_id=ids[0], **response.model_dump())
        return _result([item], secret=secret, user_id=user_id, action=action, now=now)
    outcome = await bulk_record_action(
        session,
        user_id=user_id,
        job_ids=list(ids),
        action=action,
        reason=reason,
    )
    return _result(outcome.results, secret=secret, user_id=user_id, action=action, now=now)


async def apply_all_matching(
    session: AsyncSession,
    *,
    user_id: UUID,
    token: str,
    action: Action,
    reason: str | None,
    secret: str,
    settings: UserSettings,
    now: datetime | None = None,
) -> SelectionActionResult:
    """Resolve the signed filter to real ids and apply one action to all of them."""

    decoded = decode_selection_token(secret, token, user_id=user_id, now=now)
    if _FORBIDDEN_FILTER_KEYS.intersection(decoded.filters):
        raise TokenError("selection token carries a client blocklist")
    try:
        stored = JobFilter.model_validate(decoded.filters)
    except ValidationError:
        raise TokenError("selection token filter is invalid") from None
    effective = stored.with_blocked(settings.blocked_companies)
    identifiers = await resolve_matching_ids(session, user_id=user_id, filter=effective)
    outcome = await bulk_record_action(
        session,
        user_id=user_id,
        job_ids=identifiers,
        action=action,
        reason=reason,
    )
    return _result(outcome.results, secret=secret, user_id=user_id, action=action, now=now)


def _job_state(state: UndoState) -> JobState:
    return JobState(
        action=state.action,
        archived=state.archived,
        note=state.note,
        reason=state.reason,
        updated_at=state.updated_at,
    )


async def undo_selection(
    session: AsyncSession,
    *,
    user_id: UUID,
    token: str,
    secret: str,
    now: datetime | None = None,
) -> SelectionActionResult:
    """Restore every recorded prior state, in ascending posting-id order."""

    decoded = decode_undo_token(secret, token, user_id=user_id, now=now)
    previous_by_id = {state.posting_id: state for state in decoded.previous_states}
    resulting_by_id = {state.posting_id: state for state in decoded.resulting_states}
    previous_states: list[SelectionState] = []
    current_states: list[SelectionState] = []
    affected = 0
    for posting_id in sorted(previous_by_id):
        before, after, changed = await restore_job_state(
            session,
            user_id=user_id,
            posting_id=posting_id,
            previous=_job_state(previous_by_id[posting_id]),
            resulting=_job_state(resulting_by_id[posting_id]),
        )
        previous_states.append(SelectionState(posting_id=posting_id, **before.model_dump()))
        current_states.append(SelectionState(posting_id=posting_id, **after.model_dump()))
        affected += int(changed)
    return SelectionActionResult(
        previous=previous_states,
        current=current_states,
        undo_token=None,
        affected=affected,
    )


__all__ = [
    "SELECTION_TTL",
    "UNDO_TTL",
    "SelectionActionResult",
    "SelectionFilterError",
    "SelectionState",
    "SelectionTooLarge",
    "apply_all_matching",
    "apply_ids",
    "mint_selection_token",
    "normalize_selection_filter",
    "resolve_matching_ids",
    "undo_selection",
]
