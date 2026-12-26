"""Durable public-feed cadence shared by API and discovery workers.

Only a source identifier and its next allowed request time are stored. Claims
commit before any network request, so retries, crashes, users and processes
cannot start a second synchronization pass during the upstream's interval.
There is no per-user data or profile in this source-global coordination row.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.db import session_scope

_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_CLAIM = text(
    """
    INSERT INTO source_sync_state (source, next_allowed_at)
    VALUES (:source, :deadline)
    ON CONFLICT (source) DO UPDATE
    SET next_allowed_at = EXCLUDED.next_allowed_at
    WHERE source_sync_state.next_allowed_at <= :now
    RETURNING next_allowed_at
    """
)
_DEFER = text(
    """
    INSERT INTO source_sync_state (source, next_allowed_at)
    VALUES (:source, :deadline)
    ON CONFLICT (source) DO UPDATE
    SET next_allowed_at = GREATEST(source_sync_state.next_allowed_at, EXCLUDED.next_allowed_at)
    """
)
_NEXT = text("SELECT next_allowed_at FROM source_sync_state WHERE source = :source")


def _moment(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("source sync time must be timezone-aware")
    return value.astimezone(UTC)


class PostgresSourceSync:
    async def claim(self, source: str, interval_seconds: int, now: datetime) -> datetime | None:
        if not _SOURCE.fullmatch(source):
            raise ValueError("source name is invalid")
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, int)
            or not 1 <= interval_seconds <= 86_400
        ):
            raise ValueError("source sync interval is invalid")
        moment = _moment(now)
        deadline = moment + timedelta(seconds=interval_seconds)
        async with session_scope() as session:
            granted = await session.scalar(
                _CLAIM, {"source": source, "now": moment, "deadline": deadline}
            )
            if granted is not None:
                return None
            next_allowed = await session.scalar(_NEXT, {"source": source})
            if not isinstance(next_allowed, datetime):
                raise RuntimeError("source sync state is unavailable")
            return _moment(next_allowed)

    async def defer(self, source: str, until: datetime) -> None:
        if not _SOURCE.fullmatch(source):
            raise ValueError("source name is invalid")
        async with session_scope() as session:
            await session.execute(_DEFER, {"source": source, "deadline": _moment(until)})

    async def rest(self, source: str, until: datetime) -> None:
        await self.defer(_rest_key(source), until)

    async def resting_until(self, source: str) -> datetime | None:
        async with session_scope() as session:
            until = await session.scalar(_NEXT, {"source": _rest_key(source)})
        return _moment(until) if isinstance(until, datetime) else None


def _rest_key(source: str) -> str:
    # A refusal rest is kept apart from a source's own synchronization cadence.
    return f"rest_{source}"[:32]


async def resting_sources(sources: list[str], now: datetime) -> dict[str, datetime]:
    """The sources still resting after a refusal, with when each rest ends."""

    policy = PostgresSourceSync()
    resting = {}
    for source in sources:
        until = await policy.resting_until(source)
        if until is not None and until > now:
            resting[source] = until
    return resting
