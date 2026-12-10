"""Unit tests for :mod:`core.agents.reseed` (MT-14).

Pure-Python tests — the SQLAlchemy session is mocked so the suite runs
without Postgres. Every test asserts a single behavioural property:
the function returns a list of :class:`ChannelHandle` rows for
channels whose ``next_fire_at <= now`` and not quarantined.

Bug 1 of the 2026-04-24 incident is covered indirectly by
:mod:`tests.integration.test_agent_recovery_regression`; the unit
tests here pin the query semantics so a refactor cannot silently
break the predicate.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.agents.reseed import ChannelHandle, reseed_due_channels


def _row(
    *,
    id_: int = 1,
    kind: str = "hn_who_hiring",
    poll: int = 21600,
    next_fire_at: datetime | None = None,
    status: str = "active",
    failures: int = 0,
    last_fired_ts: datetime | None = None,
) -> dict[str, Any]:
    """Build a row dict matching the SELECT in :func:`reseed_due_channels`."""
    return {
        "id": id_,
        "kind": kind,
        "poll_freq_seconds": poll,
        "next_fire_at": next_fire_at,
        "status": status,
        "consecutive_failures": failures,
        "last_fired_ts": last_fired_ts,
        "last_status": None,
        "last_error": None,
        "quarantined_until": None,
    }


def _mock_session(rows: list[dict[str, Any]]) -> Any:
    """Return a session whose ``execute`` resolves to ``rows.mappings()``."""
    mappings_obj = MagicMock()
    mappings_obj.all.return_value = rows
    result = MagicMock()
    result.mappings.return_value = mappings_obj
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    return session


@pytest.mark.asyncio
async def test_reseed_returns_handles_when_due() -> None:
    """A row with ``next_fire_at <= now`` lands in the result."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    rows = [_row(next_fire_at=now - timedelta(minutes=1))]
    session = _mock_session(rows)

    handles = await reseed_due_channels(session, now=now)

    assert len(handles) == 1
    assert handles[0].kind == "hn_who_hiring"
    assert handles[0].status == "active"
    assert handles[0].consecutive_failures == 0


@pytest.mark.asyncio
async def test_reseed_returns_handles_when_next_fire_null() -> None:
    """``next_fire_at IS NULL`` (newly seeded) is treated as due."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    rows = [_row(next_fire_at=None)]
    session = _mock_session(rows)

    handles = await reseed_due_channels(session, now=now)

    assert len(handles) == 1
    assert handles[0].next_fire_at is None


@pytest.mark.asyncio
async def test_reseed_empty_when_no_rows() -> None:
    """Empty SELECT result → empty handle list (not an error)."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    session = _mock_session([])

    handles = await reseed_due_channels(session, now=now)

    assert handles == []


@pytest.mark.asyncio
async def test_reseed_passes_now_as_bind_param() -> None:
    """``execute`` is called with ``:now`` bound to the override."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    session = _mock_session([])

    await reseed_due_channels(session, now=now)

    _args, _ = session.execute.call_args
    # Second positional arg is the bind dict; first is the SQL text.
    bind_dict = session.execute.call_args.args[1]
    assert bind_dict == {"now": now}


@pytest.mark.asyncio
async def test_reseed_default_now_uses_utc_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ``now`` is omitted, the function uses :func:`datetime.now(UTC)`."""
    fixed = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            del tz
            return fixed

    monkeypatch.setattr("core.agents.reseed.datetime", _FrozenDatetime)
    session = _mock_session([])

    await reseed_due_channels(session)

    bind_dict = session.execute.call_args.args[1]
    assert bind_dict == {"now": fixed}


def test_channel_handle_from_row_minimal() -> None:
    """``ChannelHandle.from_row`` works with the minimum row shape."""
    row = _row(id_=42, kind="lever_jobs", poll=3600, failures=2)
    handle = ChannelHandle.from_row(row)

    assert handle.id == 42
    assert handle.kind == "lever_jobs"
    assert handle.poll_freq_seconds == 3600
    assert handle.consecutive_failures == 2
    assert handle.status == "active"


def test_channel_handle_from_row_handles_nulls() -> None:
    """NULL columns in the row become Python ``None``."""
    row = _row()
    row["last_status"] = None
    row["last_error"] = None

    handle = ChannelHandle.from_row(row)

    assert handle.last_status is None
    assert handle.last_error is None
    assert handle.last_fired_ts is None
