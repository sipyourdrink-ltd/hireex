"""MT-31: unit tests for :mod:`core.billing.free_pool`.

Covers:
* Cache-hit path returns slugs from DB.
* Stale cache (> 48 h) falls back to CATALOG.
* Absent cache (first boot) falls back to CATALOG.
* ``refresh_free_pool`` with a mocked OR API writes only probed-valid slugs.
* ``refresh_free_pool`` with empty OR response returns 0 and does not write.
* ``refresh_free_pool`` with no api key short-circuits.
* ``get_free_pool`` with stale_session (pricing drift guard).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.billing.free_pool import (
    _FALLBACK_SLUGS,
    _STALE_AFTER,
    get_free_pool,
    refresh_free_pool,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_session(
    *,
    slugs: list[str] | None = None,
    refreshed_at: datetime | None = None,
) -> AsyncMock:
    """Return a mock AsyncSession with configurable cache-read behaviour."""
    session = AsyncMock()

    if slugs is None:
        # Simulate absent cache row (first boot).
        result_mock = MagicMock()
        result_mock.first.return_value = None
        session.execute.return_value = result_mock
    else:
        result_mock = MagicMock()
        ts = refreshed_at or datetime.now(UTC)
        result_mock.first.return_value = (json.dumps(slugs), ts)
        session.execute.return_value = result_mock

    return session


# ---------------------------------------------------------------------------
# get_free_pool
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cache_hit_returns_cached_slugs() -> None:
    """Fresh cache (< 48 h) returns the stored slugs, not CATALOG."""
    stored = ["some/model-a:free", "some/model-b:free"]
    session = _make_session(slugs=stored, refreshed_at=datetime.now(UTC))

    result = await get_free_pool(session)

    assert result == stored


@pytest.mark.asyncio
async def test_stale_cache_falls_back_to_catalog() -> None:
    """Cache older than 48 h is ignored; CATALOG fallback is returned."""
    stale_ts = datetime.now(UTC) - _STALE_AFTER - timedelta(minutes=1)
    stored = ["stale/model:free"]
    session = _make_session(slugs=stored, refreshed_at=stale_ts)

    result = await get_free_pool(session)

    assert result == _FALLBACK_SLUGS
    assert all(s in result for s in _FALLBACK_SLUGS)


@pytest.mark.asyncio
async def test_absent_cache_falls_back_to_catalog() -> None:
    """No cache row (first boot) → CATALOG fallback."""
    session = _make_session(slugs=None)

    result = await get_free_pool(session)

    assert result == _FALLBACK_SLUGS
    assert len(result) >= 1


@pytest.mark.asyncio
async def test_stale_session_returns_at_least_one_slug() -> None:
    """Pricing drift guard: even a completely stale session yields ≥ 1 slug."""
    # Stale session = cache absent (mimics what test_pricing_drift.py calls).
    session = _make_session(slugs=None)

    result = await get_free_pool(session)

    assert len(result) >= 1


# ---------------------------------------------------------------------------
# refresh_free_pool
# ---------------------------------------------------------------------------


def _make_or_model(slug: str, *, is_byok: bool = False) -> dict[str, Any]:
    """Return a minimal OR model dict."""
    return {"id": slug, "is_byok": is_byok}


@pytest.mark.asyncio
async def test_refresh_skips_when_no_api_key() -> None:
    """Without OR API key the refresh bails early and returns 0.

    MT-82: settings now reads through ``settings.openrouter.api_key``
    (the canonical Pydantic ``OpenRouterSettings`` sub-model) instead
    of a non-existent top-level ``settings.openrouter_api_key`` attr.
    The pre-MT-82 bug was that ``getattr`` swallowed the typo and the
    cron silently no-op'd every 04:00 UTC tick.
    """
    session = AsyncMock()
    settings_mock = MagicMock()
    settings_mock.openrouter.api_key = ""

    with patch("core.billing.free_pool.get_settings", return_value=settings_mock):
        result = await refresh_free_pool(session)

    assert result == 0
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_uses_nested_openrouter_api_key_path() -> None:
    """MT-82 regression: refresh reads ``settings.openrouter.api_key``.

    Pre-fix the code used ``getattr(settings, "openrouter_api_key", "")``
    which always returned the empty fallback (the attribute lives on
    the ``OpenRouterSettings`` sub-model, not the top-level
    ``Settings``). This pinned the dynamic free-pool to the hardcoded
    fallback triple forever; gemma-3-27b's BYOK flip then broke every
    Free user until the constant was hand-edited. This test asserts
    the canonical path is read so a regression cannot re-introduce
    the typo.
    """
    or_models = [_make_or_model("good/model:free")]

    session = _make_session(slugs=None)
    session.commit = AsyncMock()
    settings_mock = MagicMock()
    # Top-level (the buggy path) is empty — must NOT be consulted.
    settings_mock.openrouter_api_key = ""
    # Nested (the canonical path) carries the key.
    settings_mock.openrouter.api_key = "sk-test-from-nested"

    captured_keys: list[str] = []

    async def fake_fetch(*_a: Any, **_kw: Any) -> Any:
        return or_models

    async def fake_probe(_c: Any, _slug: str, key: str) -> tuple[bool, bool]:
        # MT-564: probe returns (healthy, byok_flip).
        captured_keys.append(key)
        return True, False

    with (
        patch("core.billing.free_pool.get_settings", return_value=settings_mock),
        patch("core.billing.free_pool._fetch_or_top_free", new=fake_fetch),
        patch("core.billing.free_pool._probe_slug", new=fake_probe),
        patch("core.billing.free_pool._write_cache", new=AsyncMock()),
    ):
        result = await refresh_free_pool(session)

    assert result == 1
    assert captured_keys == ["sk-test-from-nested"]


@pytest.mark.asyncio
async def test_refresh_writes_only_valid_json_slugs() -> None:
    """Only slugs that pass the 1-token probe land in the cache."""
    good_slug = "good/model:free"
    bad_slug = "bad/model:free"  # will fail probe

    or_models = [_make_or_model(good_slug), _make_or_model(bad_slug)]

    # Track what _write_cache receives.
    written: list[list[str]] = []

    async def fake_write(_session: Any, slugs: list[str]) -> None:
        written.append(slugs)

    # Session: no existing cache row.
    session = _make_session(slugs=None)
    session.commit = AsyncMock()

    settings_mock = MagicMock()
    settings_mock.openrouter.api_key = "sk-test"

    async def fake_fetch(*_args: Any, **_kwargs: Any) -> Any:
        return or_models

    async def fake_probe(_client: Any, slug: str, _key: str) -> tuple[bool, bool]:
        # MT-564: probe returns (healthy, byok_flip).
        return slug == good_slug, False

    with (
        patch("core.config.get_settings", return_value=settings_mock),
        patch("core.billing.free_pool._fetch_or_top_free", new=fake_fetch),
        patch("core.billing.free_pool._probe_slug", new=fake_probe),
        patch("core.billing.free_pool._write_cache", new=fake_write),
    ):
        result = await refresh_free_pool(session)

    assert result == 1
    assert written == [[good_slug]]


@pytest.mark.asyncio
async def test_refresh_skips_byok_models() -> None:
    """Models with ``is_byok=True`` are excluded before probing."""
    byok_slug = "byok/model:free"
    free_slug = "real/free:free"

    or_models = [
        _make_or_model(byok_slug, is_byok=True),
        _make_or_model(free_slug, is_byok=False),
    ]

    probed: list[str] = []

    async def fake_fetch(*_a: Any, **_kw: Any) -> Any:
        return or_models

    async def fake_probe(_c: Any, slug: str, _k: str) -> tuple[bool, bool]:
        # MT-564: probe returns (healthy, byok_flip).
        probed.append(slug)
        return True, False

    session = _make_session(slugs=None)
    session.commit = AsyncMock()
    settings_mock = MagicMock()
    settings_mock.openrouter.api_key = "sk-test"

    with (
        patch("core.config.get_settings", return_value=settings_mock),
        patch("core.billing.free_pool._fetch_or_top_free", new=fake_fetch),
        patch("core.billing.free_pool._probe_slug", new=fake_probe),
    ):
        await refresh_free_pool(session)

    assert byok_slug not in probed
    assert free_slug in probed


@pytest.mark.asyncio
async def test_refresh_no_healthy_writes_fallback_constant() -> None:
    """MT-89: every probe fails → force-write the hardcoded fallback triple.

    Pre-MT-89 behaviour was an early-return-0 with no cache write, so a
    previous run that wrote three BYOK-flipped slugs kept poisoning the
    resolver for the next 24 h (until the freshness window expired).
    Now the refresh job recovers gracefully by overwriting the cache
    with ``_FALLBACK_SLUGS`` whenever no candidate passed the probe —
    a known-good fallback beats known-poison every time.
    """
    or_models = [_make_or_model("bad/slug:free")]

    session = _make_session(
        slugs=["stale/slug:free"],
        refreshed_at=datetime.now(UTC),
    )

    settings_mock = MagicMock()
    settings_mock.openrouter.api_key = "sk-test"

    async def fake_fetch(*_a: Any, **_kw: Any) -> Any:
        return or_models

    async def fake_probe(_c: Any, _slug: str, _k: str) -> tuple[bool, bool]:
        # MT-564: probe returns (healthy, byok_flip).
        return False, False

    written: list[list[str]] = []

    async def fake_write(_session: Any, slugs: list[str]) -> None:
        written.append(slugs)

    with (
        patch("core.billing.free_pool.get_settings", return_value=settings_mock),
        patch("core.billing.free_pool._fetch_or_top_free", new=fake_fetch),
        patch("core.billing.free_pool._probe_slug", new=fake_probe),
        patch("core.billing.free_pool._write_cache", new=fake_write),
    ):
        result = await refresh_free_pool(session)

    assert result == len(_FALLBACK_SLUGS)
    assert written == [list(_FALLBACK_SLUGS)]


@pytest.mark.asyncio
async def test_refresh_drops_byok_flipped_slugs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-564: probe-time BYOK flip → slug dropped, NOT cooled down.

    OR can flip a slug to BYOK between the catalog filter and the probe.
    Pre-fix the probe surfaced the 4xx as "unhealthy" and the slug
    re-entered the candidate pool on the next sweep, burning master-key
    cents every day forever. Now the probe distinguishes BYOK-flip from
    a generic 4xx and drops the slug from the candidate pool outright.
    """
    flipped_slug = "byok-flipped/model:free"
    healthy_slug = "still/healthy:free"
    or_models = [_make_or_model(flipped_slug), _make_or_model(healthy_slug)]
    session = _make_session(slugs=None)
    session.commit = AsyncMock()
    settings_mock = MagicMock()
    settings_mock.openrouter.api_key = "sk-test"

    async def fake_fetch(*_a: Any, **_kw: Any) -> Any:
        return or_models

    async def fake_probe(_c: Any, slug: str, _k: str) -> tuple[bool, bool]:
        if slug == flipped_slug:
            return False, True  # BYOK flip
        return True, False

    written: list[list[str]] = []

    async def fake_write(_session: Any, slugs: list[str]) -> None:
        written.append(slugs)

    with (
        patch("core.billing.free_pool.get_settings", return_value=settings_mock),
        patch("core.billing.free_pool._fetch_or_top_free", new=fake_fetch),
        patch("core.billing.free_pool._probe_slug", new=fake_probe),
        patch("core.billing.free_pool._write_cache", new=fake_write),
    ):
        result = await refresh_free_pool(session)

    assert result == 1
    assert written == [[healthy_slug]]


@pytest.mark.asyncio
async def test_refresh_empty_or_response_returns_zero() -> None:
    """Empty catalog from OR → no write, return 0."""
    session = _make_session(slugs=None)
    session.commit = AsyncMock()
    settings_mock = MagicMock()
    settings_mock.openrouter.api_key = "sk-test"

    async def fake_fetch(*_a: Any, **_kw: Any) -> Any:
        return []

    with (
        patch("core.config.get_settings", return_value=settings_mock),
        patch("core.billing.free_pool._fetch_or_top_free", new=fake_fetch),
    ):
        result = await refresh_free_pool(session)

    assert result == 0
    session.commit.assert_not_called()
