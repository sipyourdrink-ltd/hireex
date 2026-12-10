"""Unit tests for :mod:`core.agents.quarantine` (MT-14).

The 3-strikes back-off rule is a small state machine; these tests pin
its observable behaviour:

* one failure → ``next_fire_at = now + 60s``, status stays ``active``;
* two failures → ``next_fire_at = now + 300s``, status stays ``active``;
* three failures → status flips to ``quarantined``, audit row written;
* a ``record_success`` after any number of failures resets the counter
  AND flips ``quarantined`` → ``active``;
* the back-off table caps at 24 h regardless of failure count.

A mock session captures the SQL bind params so the assertions stay
hermetic — no Postgres needed.

This module also pins **Bug 2** of the 2026-04-24 incident:
``test_hn_poll_freq_seconds_is_6h`` asserts the
:class:`HnWhoHiringSignalAdapter` polling cadence is 6 hours.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import itertools
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.agents.adapters.hn_who_hiring import HnWhoHiringSignalAdapter
from core.agents.quarantine import (
    BACKOFF_TABLE_SECONDS,
    QUARANTINE_THRESHOLD,
    _backoff_for,
    record_failure,
    record_success,
    unquarantine,
)
from core.agents.reseed import ChannelHandle


def _handle(
    *,
    id_: int = 7,
    kind: str = "hn_who_hiring",
    poll: int = 21600,
    failures: int = 0,
    status: str = "active",
) -> ChannelHandle:
    """Build a :class:`ChannelHandle` for a quarantine-test fixture."""
    return ChannelHandle(
        id=id_,
        kind=kind,
        poll_freq_seconds=poll,
        next_fire_at=None,
        status=status,
        consecutive_failures=failures,
        last_fired_ts=None,
        last_status=None,
        last_error=None,
        quarantined_until=None,
    )


def _mock_session(rowcount: int = 1) -> Any:
    """Return a session whose ``execute`` returns a row-count-aware result."""
    result = MagicMock()
    result.rowcount = rowcount
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    return session


def _bind(session: Any) -> dict[str, Any]:
    """Return the bind params from the most recent ``execute`` call."""
    return session.execute.call_args.args[1]


# --------------------------------------------------------------------------- #
# Bug 2 regression — must remain at the canonical 6-hour cadence.
# --------------------------------------------------------------------------- #


def test_hn_poll_freq_seconds_is_6h() -> None:
    """``HnWhoHiringSignalAdapter.poll_freq_seconds`` must equal 6 * 3600.

    The 2026-04-24 incident traced one of two root causes back to a
    30-day cadence on this adapter (``poll_freq_seconds = 30 * 86_400``).
    Locking the value here prevents an accidental revert: any future
    PR that touches the constant must update this assertion in the
    same change.
    """
    assert HnWhoHiringSignalAdapter.poll_freq_seconds == 6 * 3600


# --------------------------------------------------------------------------- #
# Back-off table.
# --------------------------------------------------------------------------- #


def test_backoff_first_failure_is_60_seconds() -> None:
    """First failure (count=1) maps to a 60-second back-off."""
    assert _backoff_for(1) == 60


def test_backoff_table_caps_at_24h() -> None:
    """Any failure count past the table tail clamps to 24 h."""
    assert _backoff_for(10) == 86_400
    assert _backoff_for(100) == 86_400


def test_backoff_table_is_monotone_non_decreasing() -> None:
    """The back-off table must never step backwards within an episode."""
    for prev, curr in itertools.pairwise(BACKOFF_TABLE_SECONDS):
        assert curr >= prev


# --------------------------------------------------------------------------- #
# record_success — happy path and post-quarantine.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_record_success_schedules_next_fire() -> None:
    """``next_fire_at = now + poll_freq_seconds`` on success."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    handle = _handle(poll=3600)
    session = _mock_session()

    await record_success(session, handle, now=now)

    bind = _bind(session)
    assert bind["next_fire"] == now + timedelta(seconds=3600)
    assert bind["now"] == now
    assert bind["id"] == handle.id


@pytest.mark.asyncio
async def test_record_success_resets_failure_counter_and_status() -> None:
    """``consecutive_failures = 0``, ``status = 'active'`` are pinned in SQL."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    handle = _handle(failures=2, status="quarantined")
    session = _mock_session()

    await record_success(session, handle, now=now)

    sql = str(session.execute.call_args.args[0])
    assert "consecutive_failures = 0" in sql
    assert "status = 'active'" in sql
    assert "quarantined_until = NULL" in sql


# --------------------------------------------------------------------------- #
# record_failure — back-off ramp + quarantine threshold.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_record_failure_first_strike_keeps_active() -> None:
    """First failure stays ``active`` with a 60-second back-off."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    handle = _handle(failures=0)
    session = _mock_session()

    quarantined = await record_failure(
        session,
        handle,
        error="HTTPError 503",
        now=now,
    )

    assert quarantined is False
    bind = _bind(session)
    assert bind["status"] == "active"
    assert bind["n"] == 1
    assert bind["next_fire"] == now + timedelta(seconds=60)


@pytest.mark.asyncio
async def test_record_failure_third_strike_quarantines() -> None:
    """The third consecutive failure flips ``status`` to ``quarantined``."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    handle = _handle(failures=2)  # one more failure trips the threshold
    session = _mock_session()

    quarantined = await record_failure(
        session,
        handle,
        error="HTTPError 503",
        now=now,
    )

    assert quarantined is True
    bind = _bind(session)
    assert bind["status"] == "quarantined"
    assert bind["n"] == QUARANTINE_THRESHOLD
    assert bind["quar_until"] is not None


@pytest.mark.asyncio
async def test_record_failure_emits_audit_on_quarantine() -> None:
    """Quarantine flip writes a ``channel_quarantined`` audit row."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    handle = _handle(failures=2)
    session = _mock_session()
    audit = MagicMock()
    audit.write = AsyncMock()

    await record_failure(
        session,
        handle,
        error="HTTPError 503",
        now=now,
        audit=audit,
    )

    assert audit.write.await_count == 1
    call = audit.write.await_args.kwargs
    assert call["event"] == "channel_quarantined"
    assert call["ref_ids"]["channel"] == "hn_who_hiring"
    assert call["ref_ids"]["failures"] == QUARANTINE_THRESHOLD


@pytest.mark.asyncio
async def test_record_failure_no_audit_on_first_strike() -> None:
    """First / second failures do NOT write an audit row."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    handle = _handle(failures=0)
    session = _mock_session()
    audit = MagicMock()
    audit.write = AsyncMock()

    await record_failure(
        session,
        handle,
        error="HTTPError 503",
        now=now,
        audit=audit,
    )

    audit.write.assert_not_awaited()


@pytest.mark.asyncio
async def test_record_failure_truncates_long_errors() -> None:
    """``last_error`` clamps at 1000 chars to avoid bloating the row."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    handle = _handle(failures=0)
    session = _mock_session()
    huge = "x" * 5000

    await record_failure(session, handle, error=huge, now=now)

    bind = _bind(session)
    assert len(bind["err"]) == 1000


# --------------------------------------------------------------------------- #
# unquarantine — admin route helper.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_unquarantine_emits_audit_on_success() -> None:
    """Unquarantine writes an audit row when a row was actually updated."""
    session = _mock_session(rowcount=1)
    audit = MagicMock()
    audit.write = AsyncMock()

    affected = await unquarantine(
        session,
        "hn_who_hiring",
        audit=audit,
    )

    assert affected is True
    audit.write.assert_awaited_once()
    assert audit.write.await_args.kwargs["event"] == "channel_unquarantined"


@pytest.mark.asyncio
async def test_unquarantine_returns_false_when_no_match() -> None:
    """Unknown channel kind → ``False``, no audit row."""
    session = _mock_session(rowcount=0)
    audit = MagicMock()
    audit.write = AsyncMock()

    affected = await unquarantine(
        session,
        "ghost_channel",
        audit=audit,
    )

    assert affected is False
    audit.write.assert_not_awaited()


@pytest.mark.asyncio
async def test_unquarantine_schedules_immediate_fire() -> None:
    """``next_fire_at = now`` so the next tick picks the row up at once."""
    now = datetime(2026, 4, 25, 12, 0, tzinfo=UTC)
    session = _mock_session(rowcount=1)

    await unquarantine(session, "hn_who_hiring", now=now)

    bind = _bind(session)
    assert bind["now"] == now
