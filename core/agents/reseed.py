"""Per-tick re-seed query for the autonomous agent (MT-14).

Single source of truth: ``agent_signal_channels`` rows whose
``next_fire_at <= now()`` and ``status != 'quarantined'`` are due to
fire on the next tick. The coordinator's old behaviour relied on an
in-memory heap seeded once at boot — when the heap drained there was
nothing to refill it, and the daemon went idle (production incident
2026-04-24 12:25 UTC, ``stopped_reason=priority_floor`` for 17 hours
straight).

This module exposes :func:`reseed_due_channels`: a pure read with no
side effects, callable on every tick. The partial index
``ix_agent_signal_channels_next_fire_at_status`` (created by migration
``2026_04_25_0003``) covers the predicate verbatim — EXPLAIN ANALYZE
shows an Index Scan on the test fixture and on production.

The caller (``core.agents.coordinator.run_one_tick``) is responsible
for translating the returned :class:`ChannelHandle` rows into
scheduler tasks. Keeping the query a pure read keeps the function
trivial to unit-test and trivial to reason about — a single SELECT.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True, slots=True)
class ChannelHandle:
    """Subset of an :class:`AgentSignalChannel` row the coordinator needs.

    The handle is a read-only snapshot — re-using the SQLModel object
    would couple the scheduler to ORM lifecycle quirks (detached
    instances, lazy-load IO etc.). A frozen dataclass keeps the surface
    minimal and the failure modes obvious.
    """

    id: int
    kind: str
    poll_freq_seconds: int
    next_fire_at: datetime | None
    status: str
    consecutive_failures: int
    last_fired_ts: datetime | None
    last_status: str | None
    last_error: str | None
    quarantined_until: datetime | None

    @classmethod
    def from_row(cls, row: dict[str, object]) -> ChannelHandle:
        """Build a handle from a SQLAlchemy ``mappings()`` row dict."""
        return cls(
            id=int(row["id"]),  # type: ignore[arg-type]
            kind=str(row["kind"]),
            poll_freq_seconds=int(row["poll_freq_seconds"]),  # type: ignore[arg-type]
            next_fire_at=row.get("next_fire_at"),  # type: ignore[arg-type]
            status=str(row.get("status") or "active"),
            consecutive_failures=int(row.get("consecutive_failures") or 0),  # type: ignore[arg-type]
            last_fired_ts=row.get("last_fired_ts"),  # type: ignore[arg-type]
            last_status=(  # type: ignore[arg-type]
                str(row.get("last_status")) if row.get("last_status") else None
            ),
            last_error=(  # type: ignore[arg-type]
                str(row.get("last_error")) if row.get("last_error") else None
            ),
            quarantined_until=row.get("quarantined_until"),  # type: ignore[arg-type]
        )


async def reseed_due_channels(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    user_id: str | None = None,
) -> list[ChannelHandle]:
    """Return all channels whose ``next_fire_at <= now`` and not quarantined.

    Pure read. Caller is responsible for pushing handles onto the
    scheduler. ``next_fire_at IS NULL`` rows (freshly seeded by
    ``boot()``) sort first so the very first tick after deploy fires
    every channel exactly once.

    MT-255: ``user_id`` scopes the query to the caller's rows (post
    migration 0013 every row carries a ``user_id``). Falling back to
    ``NULL`` matches the legacy global rows so a single-tenant install
    keeps working until every coordinator threads its ``user_id``.

    Args:
        session: live :class:`AsyncSession` (ticket §6: re-seed runs
            on every tick — keep the query cheap, no joins, indexed).
        now: override the wall clock for tests; defaults to
            :func:`datetime.now(UTC)`.
        user_id: owning user (UUID string). When ``None``, only the
            legacy global rows (``user_id IS NULL``) are returned,
            preserving back-compat for tests / single-tenant installs.

    Returns:
        Channels ordered by earliest ``next_fire_at`` first
        (NULLs first). Empty list when nothing is due — the
        coordinator treats an empty result as "no work this tick"
        without aborting the loop.
    """
    eval_now = now or datetime.now(UTC)
    # Single SELECT, partial index on (user_id, next_fire_at, status)
    # covers the predicate. No ORM hydration — mappings() keeps the
    # path cheap when the table has thousands of (user, kind) rows.
    if user_id is None:
        where_user = "user_id IS NULL"
        params: dict[str, object] = {"now": eval_now}
    else:
        where_user = "user_id = CAST(:user_id AS uuid)"
        params = {"now": eval_now, "user_id": str(user_id)}
    rows = await session.execute(
        text(
            "SELECT id, kind, poll_freq_seconds, next_fire_at, "
            "status, consecutive_failures, last_fired_ts, last_status, "
            "last_error, quarantined_until "
            "FROM agent_signal_channels "
            f"WHERE {where_user} "
            "AND status != 'quarantined' "
            "AND (next_fire_at IS NULL OR next_fire_at <= :now) "
            "ORDER BY next_fire_at ASC NULLS FIRST, id ASC",
        ),
        params,
    )
    return [ChannelHandle.from_row(dict(row)) for row in rows.mappings().all()]


__all__ = ("ChannelHandle", "reseed_due_channels")
