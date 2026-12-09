"""MT-576: agent fan-out trims to the user's tier-aware daily cap.

Pre-fix the agent ingest's ``_enqueue_score_batch_for_user`` handed
up to ``_FANOUT_HARD_LIMIT=200`` ids to ``score_jobs`` regardless of
plan, so a Free user (3/day) could absorb 200 paid LLM calls per
ingest tick. The API route's ``consume_cap`` gate is FastAPI dep
injection — useless on the Prefect-internal call path.

This test pins the fan-out cap behaviour at the seam by stubbing the
plan / cap / counter resolvers and asserting the trimmed list passed
to ``score_jobs``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_free_user_fanout_trimmed_to_three(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Free user with no usage today receives at most 3 ids in score_jobs."""
    from flows import agent_ingest as mod

    captured_ids: list[list[int]] = []

    async def _fake_score(*, ids: list[int], **_kw: Any) -> dict[str, int]:
        captured_ids.append(list(ids))
        return {"scored": len(ids), "failed": 0}

    # Pin the cap-resolver to the Free cap (3) and the counter to 0.
    monkeypatch.setattr(
        mod,
        "_resolve_tier_cap_for_user",
        AsyncMock(return_value=(3, "free")),
    )
    monkeypatch.setattr(mod, "_consume_today_count", AsyncMock(return_value=0))
    # Skip the Redis incr — we assert on the trimmed ids only.
    import core.cache.redis_helper as rhelper

    class _NoRedis:
        client = None
        connected = False

        async def connect(self) -> None:
            return None

    monkeypatch.setattr(rhelper, "cache", _NoRedis())

    # Patch the score_jobs import inside the helper.
    import flows.score as score_mod

    monkeypatch.setattr(score_mod, "score_jobs", _fake_score)

    await mod._enqueue_score_batch_for_user(
        "alice",
        list(range(1, 50)),
    )

    assert captured_ids == [[1, 2, 3]]


@pytest.mark.asyncio
async def test_fanout_skips_when_cap_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the user already burned their cap, the fan-out is a no-op."""
    from flows import agent_ingest as mod

    fake_score = AsyncMock()
    monkeypatch.setattr(
        mod,
        "_resolve_tier_cap_for_user",
        AsyncMock(return_value=(3, "free")),
    )
    monkeypatch.setattr(mod, "_consume_today_count", AsyncMock(return_value=3))
    import core.cache.redis_helper as rhelper

    class _NoRedis:
        client = None
        connected = False

        async def connect(self) -> None:
            return None

    monkeypatch.setattr(rhelper, "cache", _NoRedis())
    import flows.score as score_mod

    monkeypatch.setattr(score_mod, "score_jobs", fake_score)

    await mod._enqueue_score_batch_for_user("bob", [10, 11, 12, 13])

    fake_score.assert_not_called()


@pytest.mark.asyncio
async def test_pro_user_clamped_at_hard_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pro / unlimited tier still clamps at ``_FANOUT_HARD_LIMIT`` (200)."""
    from flows import agent_ingest as mod

    captured_ids: list[list[int]] = []

    async def _fake_score(*, ids: list[int], **_kw: Any) -> dict[str, int]:
        captured_ids.append(list(ids))
        return {"scored": len(ids), "failed": 0}

    # ``_resolve_tier_cap_for_user`` returns ``_FANOUT_HARD_LIMIT`` for
    # unlimited (Pro). 0 used today.
    monkeypatch.setattr(
        mod,
        "_resolve_tier_cap_for_user",
        AsyncMock(return_value=(mod._FANOUT_HARD_LIMIT, "pro")),
    )
    monkeypatch.setattr(mod, "_consume_today_count", AsyncMock(return_value=0))
    import core.cache.redis_helper as rhelper

    class _NoRedis:
        client = None
        connected = False

        async def connect(self) -> None:
            return None

    monkeypatch.setattr(rhelper, "cache", _NoRedis())
    import flows.score as score_mod

    monkeypatch.setattr(score_mod, "score_jobs", _fake_score)

    await mod._enqueue_score_batch_for_user("carol", list(range(1000)))
    assert len(captured_ids) == 1
    assert len(captured_ids[0]) == mod._FANOUT_HARD_LIMIT
