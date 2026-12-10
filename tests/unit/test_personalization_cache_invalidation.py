"""MT-530 regression — finalize / commit_profile invalidate personalization cache.

Pre-fix: ``POST /onboarding/finalize`` and ``POST /settings/commit/{key}``
wrote the canonical TOML and the JSON settings, but never invalidated
``api.routes.settings._PERSONALIZATION_CACHE``. The OnboardingGate's
immediate ``GET /settings/personalization`` post-finalize hit the 30 s
"default" snapshot and bounced the user back to ``/onboarding`` mid-
flight. ``POST /settings/personalization/skip`` and
``POST /settings/commit/{key}`` already invalidated correctly; the two
write paths above were the omission.

These tests exercise the cache-delete in isolation by importing the
real cache and asserting the route helper drops the per-user key.
"""

from __future__ import annotations

import pytest

from api.routes import settings as settings_route


@pytest.fixture(autouse=True)
def _reset_personalization_cache() -> None:
    """Drop every cached entry before / after each test so cross-test
    cache hits don't bleed into the assertions."""
    settings_route._PERSONALIZATION_CACHE.clear()
    yield
    settings_route._PERSONALIZATION_CACHE.clear()


def test_personalization_cache_delete_drops_user_key() -> None:
    """The cache exposes ``.delete(key)``; finalize / commit_profile call
    it with the per-user key. Pin the contract used by both routes."""
    cache = settings_route._PERSONALIZATION_CACHE
    user_id = "00000000-0000-0000-0000-000000000001"
    key = f"personalization:{user_id}"

    cache.set(key, {"summary": {"status": "default"}})
    cached, hit = cache.get(key)
    assert hit is True
    assert cached == {"summary": {"status": "default"}}

    cache.delete(key)
    cached_after, hit_after = cache.get(key)
    assert hit_after is False
    assert cached_after is None


def test_finalize_route_imports_personalization_cache() -> None:
    """MT-530: the finalize handler must reference the shared cache.

    A static guard catches the regression that originally stripped the
    cache delete (no test would have failed on a dropped invalidation
    because the disk side effects are correct). We assert the symbol
    is resolvable in the route module's import surface so a future
    rename of ``_PERSONALIZATION_CACHE`` doesn't silently de-wire the
    invalidation again.
    """
    import inspect

    from api.routes import onboarding as onboarding_route

    src = inspect.getsource(onboarding_route)
    assert "_PERSONALIZATION_CACHE" in src, (
        "MT-530: /onboarding/finalize must invalidate the personalization "
        "cache after a successful commit; this guard fires if the import "
        "or the .delete(key) call disappears again."
    )
    assert ".delete(" in src
    assert "personalization:" in src


def test_commit_profile_route_imports_personalization_cache() -> None:
    """Same guard for the legacy ``/settings/commit/{key}`` write path."""
    import inspect

    from api.routes import auto_profile as auto_profile_route

    src = inspect.getsource(auto_profile_route)
    assert "_PERSONALIZATION_CACHE" in src
    assert ".delete(" in src
    assert "personalization:" in src
