"""``api.deps.limits.consume_cap`` — the per-user daily counter dependency.

Covers:

* an unknown metric has no cap and passes through without touching Redis;
* a capped metric increments the caller's counter and passes while the
  count is at or below the cap;
* the first call over the cap answers 429 with a ``Retry-After`` header
  and a ``{"metric", "cap", "used"}`` body;
* a missing Redis client fails open;
* the cap table is flat: one entry, the same for every user.

Redis is a small in-memory double that implements the pipeline calls
:func:`core.limits.incr_today` makes, so no server is needed.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import HTTPException
import pytest

from api.deps import limits as limits_dep
from api.deps.limits import consume_cap
from core.db.models import User
from core.limits import (
    DAILY_CAPS,
    DAILY_SCORING_JOBS,
    DAILY_TRIAGE_REFRESHES,
    SCORE_RETENTION_DAYS,
    cap_key,
    get_today,
)


class _FakePipeline:
    def __init__(self, store: _FakeRedis) -> None:
        self._store = store
        self._ops: list[tuple[Any, ...]] = []

    async def __aenter__(self) -> _FakePipeline:
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False

    def incr(self, key: str) -> None:
        self._ops.append(("incr", key))

    def expire(self, key: str, ttl: int) -> None:
        self._ops.append(("expire", key, ttl))

    async def execute(self) -> list[Any]:
        out: list[Any] = []
        for op in self._ops:
            if op[0] == "incr":
                self._store.counts[op[1]] = self._store.counts.get(op[1], 0) + 1
                out.append(self._store.counts[op[1]])
            else:
                self._store.ttls[op[1]] = op[2]
                out.append(True)
        return out


class _FakeRedis:
    """The subset of ``redis.asyncio.Redis`` the daily counter uses."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    def pipeline(self, transaction: bool = False) -> _FakePipeline:
        del transaction
        return _FakePipeline(self)

    async def get(self, key: str) -> bytes | None:
        value = self.counts.get(key)
        return None if value is None else str(value).encode()


def _user() -> User:
    return User(id=uuid4(), email="user@hireex.test", is_admin=False)


def _use_redis(monkeypatch: pytest.MonkeyPatch, client: object | None) -> None:
    async def _client() -> object | None:
        return client

    monkeypatch.setattr(limits_dep, "_redis_client", _client)


def test_cap_table_is_flat() -> None:
    """One enforced metric; the limits are plain module constants."""
    assert DAILY_CAPS == {"score.rescore": DAILY_SCORING_JOBS}
    assert DAILY_SCORING_JOBS == 200
    assert DAILY_TRIAGE_REFRESHES == 24
    assert SCORE_RETENTION_DAYS == 180


@pytest.mark.asyncio
async def test_unknown_metric_passes_without_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A metric with no cap is a pass-through and never reaches Redis."""

    async def _boom() -> object:
        raise AssertionError("Redis must not be used for an uncapped metric")

    monkeypatch.setattr(limits_dep, "_redis_client", _boom)
    user = _user()
    assert (await consume_cap("nope.unknown")(user=user)) is user


@pytest.mark.asyncio
async def test_capped_metric_counts_and_passes_up_to_the_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = _FakeRedis()
    _use_redis(monkeypatch, redis)
    monkeypatch.setitem(DAILY_CAPS, "score.rescore", 2)
    user = _user()
    dep = consume_cap("score.rescore")

    assert (await dep(user=user)) is user
    assert (await dep(user=user)) is user

    key = cap_key(user.id, "score.rescore")
    assert redis.counts == {key: 2}
    assert redis.ttls[key] > 0
    assert await get_today(redis, user.id, "score.rescore") == 2  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_over_cap_answers_429_with_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = _FakeRedis()
    _use_redis(monkeypatch, redis)
    monkeypatch.setitem(DAILY_CAPS, "score.rescore", 1)
    user = _user()
    dep = consume_cap("score.rescore")

    await dep(user=user)
    with pytest.raises(HTTPException) as info:
        await dep(user=user)

    assert info.value.status_code == 429
    assert info.value.detail == {"metric": "score.rescore", "cap": 1, "used": 2}
    assert info.value.headers is not None
    assert int(info.value.headers["Retry-After"]) > 0


@pytest.mark.asyncio
async def test_counters_are_per_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """One user reaching the cap does not block another user."""
    redis = _FakeRedis()
    _use_redis(monkeypatch, redis)
    monkeypatch.setitem(DAILY_CAPS, "score.rescore", 1)
    dep = consume_cap("score.rescore")
    first, second = _user(), _user()

    await dep(user=first)
    with pytest.raises(HTTPException):
        await dep(user=first)
    assert (await dep(user=second)) is second


@pytest.mark.asyncio
async def test_missing_redis_fails_open(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_redis(monkeypatch, None)
    user = _user()
    assert (await consume_cap("score.rescore")(user=user)) is user
