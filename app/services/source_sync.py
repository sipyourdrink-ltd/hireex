"""Durable public-feed cadence shared by API and discovery workers.

Only public source coordination and posting status are stored. Claims
commit before any network request, so retries, crashes, users and processes
cannot start a second synchronization pass during the upstream's interval.
There is no per-user data or profile in this source-global coordination row.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from app.db import session_scope
from app.tables.jobs import JobicyStatusRow, JobPostingRow, PostingClosureRow
from domain.job_query import removal_conditions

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

    async def jobicy_ids(self, now: datetime) -> list[int]:
        """Rotate by last check, using first sighting for previously unchecked jobs."""

        job = JobPostingRow
        status = JobicyStatusRow
        expiry = PostingClosureRow
        moment = _moment(now)
        query = (
            select(job.source_job_id)
            .outerjoin(status, status.posting_id == job.id)
            .outerjoin(expiry, expiry.posting_id == job.id)
            .where(
                job.source == "jobicy",
                job.url.regexp_match(r"^https://jobicy\.com(?::443)?/jobs/[^/?#]+", flags="i"),
                job.source_job_id.regexp_match(r"^[1-9][0-9]{0,15}$"),
                or_(func.length(job.source_job_id) < 16, job.source_job_id <= "9007199254740991"),
                or_(expiry.closes_at.is_(None), expiry.closes_at > moment),
                # A later feed observation can warrant rechecking a closed ID.
                or_(
                    status.status.is_(None),
                    status.status != "closed",
                    job.collected_at > status.checked_at,
                ),
                *removal_conditions(job),
            )
            .order_by(func.coalesce(status.checked_at, job.first_seen_at), job.id)
            .limit(100)
        )
        async with session_scope() as session:
            ids = await session.scalars(query)
            return [int(value) for value in ids if value is not None]

    async def record_jobicy_statuses(self, statuses: Mapping[int, str], now: datetime) -> None:
        """Commit a validated batch atomically, ignoring a delayed older pass."""

        job = JobPostingRow
        status = JobicyStatusRow
        moment = _moment(now)
        by_id = {str(key): value for key, value in statuses.items()}
        async with session_scope() as session:
            rows = await session.execute(
                select(job.id, job.source_job_id).where(
                    job.source == "jobicy", job.source_job_id.in_(by_id)
                )
            )
            values = [
                {"posting_id": key, "status": by_id[identifier], "checked_at": moment}
                for key, identifier in rows
                if identifier is not None
            ]
            if values:
                statement = insert(status).values(values)
                await session.execute(
                    statement.on_conflict_do_update(
                        index_elements=[status.posting_id],
                        set_={
                            # An inconclusive recheck keeps the prior closure
                            # in force but stays eligible for another batch.
                            "status": case(
                                (
                                    status.status.in_(("closed", "recheck"))
                                    & (statement.excluded.status == "unknown"),
                                    "recheck",
                                ),
                                else_=statement.excluded.status,
                            ),
                            "checked_at": statement.excluded.checked_at,
                        },
                        where=status.checked_at < statement.excluded.checked_at,
                    )
                )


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
