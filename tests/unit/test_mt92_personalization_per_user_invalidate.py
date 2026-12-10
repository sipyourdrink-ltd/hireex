"""MT-92 — personalization cache invalidates per-user, not globally.

Two sibling regressions: ``TTLCache.clear()`` (called by
``commit_settings_response`` and the skip endpoint) used to flush every
tenant's hot path. The fix:

* :class:`api.cache.TTLCache` learns ``delete(key)``;
* the settings routes call
  ``_PERSONALIZATION_CACHE.delete(f"personalization:{user_id}")``
  instead of ``clear()``;
* a static check pins the contract so a future regression trips here.
"""

from __future__ import annotations

import inspect

from api import cache as cache_mod
from api.routes import settings as settings_mod


def test_ttl_cache_exposes_delete() -> None:
    """The cache type must expose per-key invalidation (MT-92 contract)."""
    assert hasattr(cache_mod.TTLCache, "delete")


def test_settings_routes_use_per_key_delete_not_clear() -> None:
    """Neither commit nor skip may call ``_PERSONALIZATION_CACHE.clear()``."""
    src = inspect.getsource(settings_mod)
    assert "_PERSONALIZATION_CACHE.clear()" not in src, (
        "MT-92: ``clear()`` flushes every tenant — must use ``delete`` instead"
    )
    assert "_PERSONALIZATION_CACHE.delete(" in src, (
        "MT-92: per-key ``delete`` is the canonical invalidation"
    )


def test_per_key_delete_isolates_tenants() -> None:
    """Bob's commit must not flush Alice's hot cache slot."""
    c = cache_mod.TTLCache(ttl_seconds=30)
    c.set("personalization:alice", {"u": "alice"})
    c.set("personalization:bob", {"u": "bob"})
    assert c.delete("personalization:bob") is True
    body, hit = c.get("personalization:alice")
    assert hit is True
    assert body == {"u": "alice"}
