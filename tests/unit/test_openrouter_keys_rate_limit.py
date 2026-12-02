"""Rate-limit + observability wrapper tests (incident MT-OR-LEAK).

Locks in the defence-in-depth invariants for
:mod:`core.billing.openrouter_keys`:

* The 4th create within 24h raises :class:`OpenRouterKeyCreateRateLimited`
  (caps default at 3).
* A successful create still emits ``or.key.created`` with the immediate
  caller's function + module so leak spikes are attributable.
* Redis-unavailable degrades to *open-fail* — the limiter does not
  block creates when the cache layer is down (otherwise an outage
  could lock every user out of OR provisioning).
* The wrapper does NOT re-implement the upstream create — it forwards
  to a patchable seam, so we know the real ``provision_user_key`` is
  the only HTTP call site.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from core.billing import openrouter_keys as ork

# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


class _FakePipeline:
    """In-memory ``redis.asyncio`` pipeline stub.

    MT-591: the wrapper now ships INCR + EXPIRE in a single pipeline so
    a Redis flap cannot leave the bucket without a TTL. The pipeline
    queues ops and replays them on ``execute()``; same external shape
    as ``redis.asyncio.client.Pipeline``.
    """

    def __init__(self, redis: _FakeRedis) -> None:
        self._redis = redis
        self._ops: list[tuple[str, tuple[Any, ...]]] = []

    def incr(self, key: str) -> _FakePipeline:
        self._ops.append(("incr", (key,)))
        return self

    def expire(self, key: str, seconds: int) -> _FakePipeline:
        self._ops.append(("expire", (key, seconds)))
        return self

    async def execute(self) -> list[Any]:
        results: list[Any] = []
        for op, args in self._ops:
            results.append(await getattr(self._redis, op)(*args))
        self._ops.clear()
        return results

    async def __aenter__(self) -> _FakePipeline:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class _FakeRedis:
    """Minimal in-memory replacement for ``redis.asyncio.Redis``.

    Exposes the four coroutines the wrapper touches: ``incr``, ``decr``,
    ``expire`` and the ``pipeline`` builder. The counter is a plain
    dict so the tests are deterministic without an external Redis.
    """

    def __init__(self) -> None:
        self.store: dict[str, int] = {}
        self.expires: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.store[key] = self.store.get(key, 0) + 1
        return self.store[key]

    async def decr(self, key: str) -> int:
        self.store[key] = self.store.get(key, 0) - 1
        return self.store[key]

    async def expire(self, key: str, seconds: int) -> bool:
        self.expires[key] = seconds
        return True

    def pipeline(self, transaction: bool = True) -> _FakePipeline:
        return _FakePipeline(self)


class _FakeCache:
    """Stand-in for ``core.cache.redis_helper.cache``."""

    def __init__(self, *, connected: bool = True) -> None:
        self.client: _FakeRedis | None = _FakeRedis() if connected else None
        self.connected = connected


@pytest.fixture
def fake_cache(monkeypatch: pytest.MonkeyPatch) -> _FakeCache:
    """Connected Redis fake patched in for the whole module-under-test."""
    fc = _FakeCache(connected=True)
    monkeypatch.setattr(
        "core.cache.redis_helper.cache",
        fc,
        raising=True,
    )
    return fc


@pytest.fixture
def fake_provision(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Patch the wrapped ``provision_user_key`` seam in the module under test.

    Importantly we patch ``ork.provision_user_key`` (the bound name
    inside :mod:`core.billing.openrouter_keys`) so the wrapper uses the
    fake even though the original is imported at module load time.
    """
    fake = AsyncMock()
    fake.return_value = MagicMock(
        key_hash="hash-deadbeef",
        full_key="sk-or-v1-test",
        label="hireex-test",
    )
    monkeypatch.setattr(ork, "provision_user_key", fake)
    return fake


# --------------------------------------------------------------------------- #
# Rate-limit semantics
# --------------------------------------------------------------------------- #


async def test_first_three_creates_succeed(
    fake_cache: _FakeCache,
    fake_provision: AsyncMock,
) -> None:
    """First three creates within the window must all succeed."""
    uid = uuid4()
    for _ in range(3):
        result = await ork.create_user_key_rate_limited(
            uid,
            "user1@example.com",
            max_per_day=3,
        )
        assert result.full_key == "sk-or-v1-test"

    assert fake_provision.await_count == 3
    # The bucket key must carry the user_id.
    assert any(str(uid) in k for k in (fake_cache.client or _FakeRedis()).store), (
        "rate-limit bucket key missing user_id"
    )


async def test_fourth_create_raises_rate_limited(
    fake_cache: _FakeCache,
    fake_provision: AsyncMock,
) -> None:
    """The 4th create within 24h must raise and NOT call the wrapped fn."""
    uid = uuid4()
    for _ in range(3):
        await ork.create_user_key_rate_limited(
            uid,
            "user1@example.com",
            max_per_day=3,
        )

    fake_provision.reset_mock()
    with pytest.raises(ork.OpenRouterKeyCreateRateLimited):
        await ork.create_user_key_rate_limited(
            uid,
            "user1@example.com",
            max_per_day=3,
        )
    # The wrapped create must NOT have run — the limiter short-circuits.
    assert fake_provision.await_count == 0


async def test_rate_limit_is_per_user(
    fake_cache: _FakeCache,
    fake_provision: AsyncMock,
) -> None:
    """Different users must each get their own 3-create budget."""
    uid_a = uuid4()
    uid_b = uuid4()
    for _ in range(3):
        await ork.create_user_key_rate_limited(
            uid_a,
            "a@example.com",
            max_per_day=3,
        )

    # User B should still be allowed three creates of their own.
    for _ in range(3):
        await ork.create_user_key_rate_limited(
            uid_b,
            "b@example.com",
            max_per_day=3,
        )

    assert fake_provision.await_count == 6
    # And the 4th for either user must trip the limit.
    with pytest.raises(ork.OpenRouterKeyCreateRateLimited):
        await ork.create_user_key_rate_limited(
            uid_a,
            "a@example.com",
            max_per_day=3,
        )


async def test_first_hit_seals_window_with_expire(
    fake_cache: _FakeCache,
    fake_provision: AsyncMock,
) -> None:
    """First INCR must be followed by an EXPIRE so the bucket auto-resets."""
    uid = uuid4()
    await ork.create_user_key_rate_limited(
        uid,
        "user1@example.com",
        max_per_day=3,
    )

    client = fake_cache.client
    assert client is not None
    key = ork._redis_key(uid)
    assert key in client.expires, "EXPIRE not set on first create"
    # 24h ± a few seconds — module constant is the source of truth.
    assert client.expires[key] == ork._WINDOW_SECONDS


async def test_redis_unavailable_open_fails(
    monkeypatch: pytest.MonkeyPatch,
    fake_provision: AsyncMock,
) -> None:
    """Cache disconnected → wrapper still calls through (open-fail)."""
    monkeypatch.setattr(
        "core.cache.redis_helper.cache",
        _FakeCache(connected=False),
        raising=True,
    )
    uid = uuid4()
    # Even ten creates must succeed when Redis is down — Agent 1's
    # idempotency check is the only gate in that mode.
    for _ in range(10):
        await ork.create_user_key_rate_limited(
            uid,
            "user1@example.com",
            max_per_day=3,
        )
    assert fake_provision.await_count == 10


# --------------------------------------------------------------------------- #
# Caller-attribution log
# --------------------------------------------------------------------------- #


async def test_create_emits_caller_attribution_log(
    fake_cache: _FakeCache,
    fake_provision: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The structured ``or.key.created`` log includes caller_func + caller_file.

    Operators grep this token to find the regression's source. Locked
    in here so a future refactor cannot silently drop the attribution.
    """
    import logging

    caplog.set_level(logging.INFO, logger="core.billing.openrouter_keys")

    async def caller_under_a_known_name(uid: Any) -> None:
        await ork.create_user_key_rate_limited(
            uid,
            "user1@example.com",
            max_per_day=3,
        )

    uid = uuid4()
    await caller_under_a_known_name(uid)

    creates = [r for r in caplog.records if "or.key.created" in r.getMessage()]
    assert creates, f"or.key.created not logged. records={caplog.records!r}"
    msg = creates[0].getMessage()
    assert "caller_func=caller_under_a_known_name" in msg, msg
    assert "caller_file=" in msg and "tests" in msg, msg


async def test_rate_limit_emits_loud_log(
    fake_cache: _FakeCache,
    fake_provision: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Hitting the cap must emit ``or.key.create_rate_limited`` at ERROR."""
    import logging

    caplog.set_level(logging.ERROR, logger="core.billing.openrouter_keys")
    uid = uuid4()
    for _ in range(3):
        await ork.create_user_key_rate_limited(
            uid,
            "user1@example.com",
            max_per_day=3,
        )

    with pytest.raises(ork.OpenRouterKeyCreateRateLimited):
        await ork.create_user_key_rate_limited(
            uid,
            "user1@example.com",
            max_per_day=3,
        )

    rate_limited = [
        r for r in caplog.records if "or.key.create_rate_limited" in r.getMessage()
    ]
    assert rate_limited, "loud rate-limit log missing"
    assert rate_limited[0].levelno == logging.ERROR


# --------------------------------------------------------------------------- #
# MT-591 — counter rolls back on provision failure
# --------------------------------------------------------------------------- #


async def test_failed_provision_rolls_back_counter(
    fake_cache: _FakeCache,
    fake_provision: AsyncMock,
) -> None:
    """A failing ``provision_user_key`` must NOT consume a slot.

    MT-591 regression: pre-fix, three transient OR 5xx retries pinned
    the counter at 3/3 with zero keys minted, locking the user out for
    24h. The wrapper must DECR back on raise so only successful creates
    burn budget.
    """
    import httpx

    uid = uuid4()
    fake_provision.side_effect = httpx.TimeoutException("transient")

    # Three failing attempts.
    for _ in range(3):
        with pytest.raises(httpx.TimeoutException):
            await ork.create_user_key_rate_limited(
                uid,
                "user1@example.com",
                max_per_day=3,
            )

    client = fake_cache.client
    assert client is not None
    key = ork._redis_key(uid)
    # Counter must be rolled back to 0 — no successful create happened.
    assert client.store.get(key, 0) == 0, (
        "MT-591 regression: failed provision left a phantom INCR that "
        "would lock the user out for 24h."
    )

    # The fourth (now successful) create should still be allowed.
    fake_provision.side_effect = None
    fake_provision.return_value = MagicMock(
        key_hash="hash-deadbeef",
        full_key="sk-or-v1-test",
        label="hireex-test",
    )
    result = await ork.create_user_key_rate_limited(
        uid,
        "user1@example.com",
        max_per_day=3,
    )
    assert result.full_key == "sk-or-v1-test"
    assert client.store.get(key, 0) == 1


async def test_pipeline_seals_window_with_expire(
    fake_cache: _FakeCache,
    fake_provision: AsyncMock,
) -> None:
    """MT-591: every INCR re-stamps EXPIRE so the bucket can never lack a TTL.

    Pre-fix only the first INCR set EXPIRE; a Redis flap on that single
    call left the bucket immortal forever. The pipeline now ships
    INCR+EXPIRE atomically and re-stamps on every call.
    """
    uid = uuid4()
    for _ in range(2):
        await ork.create_user_key_rate_limited(
            uid,
            "user1@example.com",
            max_per_day=3,
        )

    client = fake_cache.client
    assert client is not None
    key = ork._redis_key(uid)
    assert key in client.expires, "EXPIRE must be set on every INCR"
    assert client.expires[key] == ork._WINDOW_SECONDS
