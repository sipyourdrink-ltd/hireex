"""MT-122 — donor query carries no `u.id::text` cast.

After MT-38 retyped ``job_scores.user_id`` to ``uuid``, the donor
query in :func:`core.scoring.reuse.find_donor` still compared
``js.user_id = u.id::text``. Postgres refuses that as
``operator does not exist: uuid = text`` and the wrapper in
``score_and_persist`` had no try/except around the call — so every
scoring tick raised a ``ProgrammingError`` that the Prefect flow
caught as a generic failure. ``score_reuse_audit`` stayed empty;
MT-15 was closed-but-unfinished against zero data.

The fix drops the cast on the wrong side and binds ``:user_id``
through ``CAST(... AS uuid)`` so the driver-level type adaptation
matches the column type.

This test pins the contract by introspecting the SQL string the
helper prepares — the donor's bind value is a UUID column and the
join predicate is uuid-vs-uuid.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from core.scoring.reuse import find_donor


def _capture_sql() -> tuple[AsyncMock, list[str]]:
    """Build a session that records the SQL text of every execute."""
    seen: list[str] = []
    session = AsyncMock()
    result = MagicMock()
    result.first.return_value = None

    async def _capture(stmt, params=None):
        seen.append(str(stmt))
        return result

    session.execute = AsyncMock(side_effect=_capture)
    return session, seen


def test_find_donor_sql_drops_uuid_text_cast() -> None:
    """The legacy ``u.id::text`` predicate is gone."""
    session, seen = _capture_sql()
    asyncio.run(
        find_donor(
            session,
            user_id="00000000-0000-0000-0000-000000000001",
            job_id=1,
            threshold=0.95,
        ),
    )
    assert seen, "find_donor must call execute"
    sql = seen[0]
    assert "u.id::text" not in sql, (
        "Legacy uuid=text join predicate is back; MT-122 regressed."
    )


def test_find_donor_sql_casts_user_id_param_to_uuid() -> None:
    """Both sides of the join compare uuid-to-uuid."""
    session, seen = _capture_sql()
    asyncio.run(
        find_donor(
            session,
            user_id="00000000-0000-0000-0000-000000000001",
            job_id=1,
            threshold=0.95,
        ),
    )
    sql = seen[0]
    # The me CTE and the WHERE both bind via CAST(:user_id AS uuid).
    assert "CAST(:user_id AS uuid)" in sql
    assert "js.user_id = u.id" in sql


def test_find_donor_passes_user_id_str_unchanged() -> None:
    """The ``:user_id`` bind is the stringified UUID — driver casts it."""
    session = AsyncMock()
    result = MagicMock()
    result.first.return_value = None
    captured: list[dict] = []

    async def _capture(stmt, params=None):
        if params:
            captured.append(dict(params))
        return result

    session.execute = AsyncMock(side_effect=_capture)
    asyncio.run(
        find_donor(
            session,
            user_id="00000000-0000-0000-0000-000000000001",
            job_id=1,
            threshold=0.95,
        ),
    )
    assert captured
    assert captured[0]["user_id"] == "00000000-0000-0000-0000-000000000001"
