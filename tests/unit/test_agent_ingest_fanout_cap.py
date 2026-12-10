"""MT-576: agent fan-out trims to the remainder of the daily scoring cap.

The agent ingest's ``_enqueue_score_batch_for_user`` hands ids to
``score_jobs`` on a Prefect-internal call path, where the API route's
``consume_cap`` dependency does not run. The helper therefore applies
the same daily cap itself (:data:`core.limits.DAILY_CAPS`, the same for
every user) and never submits more than ``_FANOUT_HARD_LIMIT`` ids in
one tick.

These tests pin that behaviour at the seam by stubbing the counter and
asserting the trimmed list passed to ``score_jobs``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.limits import DAILY_CAPS, DAILY_SCORING_JOBS


class _NoRedis:
    """Stand-in for the Redis cache singleton: never connected."""

    client = None
    connected = False

    async def connect(self) -> None:
        return None


def _stub_seams(
    monkeypatch: pytest.MonkeyPatch,
    *,
    used_today: int,
    score_jobs: Any,
) -> Any:
    """Stub the admin probe, the counter, Redis and ``score_jobs``."""
    import core.cache.redis_helper as rhelper
    from flows import agent_ingest as mod
    import flows.score as score_mod

    monkeypatch.setattr(score_mod, "_user_is_admin", AsyncMock(return_value=False))
    monkeypatch.setattr(
        mod,
        "_consume_today_count",
        AsyncMock(return_value=used_today),
    )
    # Skip the Redis incr — we assert on the trimmed ids only.
    monkeypatch.setattr(rhelper, "cache", _NoRedis())
    monkeypatch.setattr(score_mod, "score_jobs", score_jobs)
    return mod


def test_scoring_cap_is_the_flat_daily_limit() -> None:
    """The fan-out reads the one cap that applies to every user."""
    from flows import agent_ingest as mod

    assert DAILY_CAPS[mod._SCORE_METRIC] == DAILY_SCORING_JOBS == 200
    assert mod._FANOUT_HARD_LIMIT == 200


@pytest.mark.asyncio
async def test_fanout_trimmed_to_cap_remainder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With 3 jobs left in today's cap, score_jobs receives at most 3 ids."""
    captured_ids: list[list[int]] = []

    async def _fake_score(*, ids: list[int], **_kw: Any) -> dict[str, int]:
        captured_ids.append(list(ids))
        return {"scored": len(ids), "failed": 0}

    mod = _stub_seams(
        monkeypatch,
        used_today=DAILY_SCORING_JOBS - 3,
        score_jobs=_fake_score,
    )

    await mod._enqueue_score_batch_for_user(
        "alice",
        list(range(1, 50)),
    )

    assert captured_ids == [[1, 2, 3]]


@pytest.mark.asyncio
async def test_fanout_skips_when_cap_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the user already used the whole cap, the fan-out is a no-op."""
    fake_score = AsyncMock()
    mod = _stub_seams(
        monkeypatch,
        used_today=DAILY_SCORING_JOBS,
        score_jobs=fake_score,
    )

    await mod._enqueue_score_batch_for_user("bob", [10, 11, 12, 13])

    fake_score.assert_not_called()


@pytest.mark.asyncio
async def test_fanout_clamped_at_hard_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no usage today, a large batch still clamps at 200 ids."""
    captured_ids: list[list[int]] = []

    async def _fake_score(*, ids: list[int], **_kw: Any) -> dict[str, int]:
        captured_ids.append(list(ids))
        return {"scored": len(ids), "failed": 0}

    mod = _stub_seams(monkeypatch, used_today=0, score_jobs=_fake_score)

    await mod._enqueue_score_batch_for_user("carol", list(range(1000)))
    assert len(captured_ids) == 1
    assert len(captured_ids[0]) == mod._FANOUT_HARD_LIMIT
    assert captured_ids[0] == list(range(200))
