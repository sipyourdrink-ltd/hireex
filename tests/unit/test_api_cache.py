"""Unit tests for ``api.cache.TTLCache``.

MT-204: extended to assert the bounded ``maxsize`` LRU contract — the
old unbounded ``dict`` would have accepted unlimited keys.
"""

from __future__ import annotations

import time

from api.cache import TTLCache


def test_set_then_get_returns_hit() -> None:
    c = TTLCache(ttl_seconds=30)
    k = TTLCache.key({"limit": 50, "offset": 0})
    c.set(k, {"items": [], "total": 0})
    body, hit = c.get(k)
    assert hit is True
    assert body == {"items": [], "total": 0}


def test_get_miss_on_unknown_key() -> None:
    c = TTLCache()
    body, hit = c.get("does-not-exist")
    assert hit is False
    assert body is None


def test_expired_entries_are_evicted() -> None:
    c = TTLCache(ttl_seconds=1)
    k = TTLCache.key({"q": "python"})
    c.set(k, {"cached": True})
    # Force expiry by sleeping past the TTL.
    time.sleep(1.05)
    body, hit = c.get(k)
    assert hit is False
    assert body is None
    # Underlying ``cachetools.TTLCache`` evicts on access — confirm.
    assert len(c) == 0


def test_key_is_insensitive_to_param_order() -> None:
    k1 = TTLCache.key({"a": 1, "b": 2, "c": None})
    k2 = TTLCache.key({"c": None, "b": 2, "a": 1})
    assert k1 == k2


def test_key_distinguishes_different_values() -> None:
    k1 = TTLCache.key({"min_score": 50})
    k2 = TTLCache.key({"min_score": 60})
    assert k1 != k2


def test_clear_drops_all_entries() -> None:
    c = TTLCache()
    c.set(TTLCache.key({"x": 1}), {"ok": True})
    c.set(TTLCache.key({"x": 2}), {"ok": True})
    c.clear()
    assert len(c) == 0


def test_maxsize_caps_total_entries() -> None:
    """MT-204: cache must honour ``maxsize`` — older entries evicted."""
    c = TTLCache(ttl_seconds=300, maxsize=4)
    for i in range(20):
        c.set(TTLCache.key({"i": i}), {"i": i})
    # Bounded by maxsize regardless of the number of inserts.
    assert len(c) == 4


def test_long_soak_no_unbounded_growth() -> None:
    """5 K random ``set()``s with maxsize=1024 stays at exactly 1024."""
    c = TTLCache(ttl_seconds=300, maxsize=1024)
    for i in range(5_000):
        c.set(TTLCache.key({"i": i}), {"payload": i})
    assert len(c) == 1024


def test_delete_drops_only_target_key() -> None:
    """MT-92: per-key invalidation must not flush other tenants' slots."""
    c = TTLCache(ttl_seconds=30)
    c.set("personalization:alice", {"u": "alice"})
    c.set("personalization:bob", {"u": "bob"})
    c.set("personalization:carol", {"u": "carol"})

    assert c.delete("personalization:bob") is True

    body, hit = c.get("personalization:bob")
    assert hit is False
    assert body is None

    # Alice and Carol's hot cache slots survive Bob's commit.
    assert c.get("personalization:alice")[1] is True
    assert c.get("personalization:carol")[1] is True


def test_delete_unknown_key_returns_false() -> None:
    """``delete`` is idempotent — missing key is a no-op, not an error."""
    c = TTLCache()
    assert c.delete("never-set") is False


def test_clear_for_user_drops_only_owner_slice() -> None:
    """MT-515: per-tenant invalidation never touches another tenant's slot."""
    c = TTLCache(ttl_seconds=30)
    c.set(TTLCache.key({"user_id": "alice", "p": 1}), {"who": "alice"}, owner="alice")
    c.set(TTLCache.key({"user_id": "alice", "p": 2}), {"who": "alice"}, owner="alice")
    c.set(TTLCache.key({"user_id": "bob", "p": 1}), {"who": "bob"}, owner="bob")

    dropped = c.clear_for_user("alice")
    assert dropped == 2
    assert len(c) == 1
    # Bob's hot cache slot survives Alice's mutation.
    body, hit = c.get(TTLCache.key({"user_id": "bob", "p": 1}))
    assert hit is True
    assert body == {"who": "bob"}


def test_clear_for_user_unknown_owner_is_noop() -> None:
    """MT-515: unknown owner returns 0 and leaves the cache intact."""
    c = TTLCache(ttl_seconds=30)
    c.set(TTLCache.key({"user_id": "alice"}), {"who": "alice"}, owner="alice")
    assert c.clear_for_user("nobody") == 0
    assert len(c) == 1


def test_clear_for_user_empty_id_is_noop() -> None:
    """Empty ``user_id`` must not match the global ``owner=None`` slot."""
    c = TTLCache(ttl_seconds=30)
    c.set(TTLCache.key({"user_id": "alice"}), {"who": "alice"}, owner="alice")
    c.set("legacy-global-key", {"who": "global"}, owner=None)
    assert c.clear_for_user("") == 0
    assert len(c) == 2


def test_jobs_mutations_use_per_user_invalidation_not_clear() -> None:
    """MT-515: mutation handlers must call ``_user_invalidate``, not ``.clear()``.

    Static check pins the contract so a future regression that
    reintroduces the fleet-wide ``_LIST_CACHE.clear()`` pattern trips
    here instead of silently flushing every tenant's hot path.
    """
    import inspect

    from api.routes import jobs as jobs_mod, rescore as rescore_mod

    for mod in (jobs_mod, rescore_mod):
        src = inspect.getsource(mod)
        assert "_LIST_CACHE.clear()" not in src, (
            f"MT-515: {mod.__name__} must not flush every tenant on a "
            "single mutation — call ``_user_invalidate(user_id)`` instead"
        )
        assert "_STATS_CACHE.clear()" not in src, (
            f"MT-515: {mod.__name__} must not flush every tenant on a "
            "single mutation — call ``_user_invalidate(user_id)`` instead"
        )
        assert "_FACETS_CACHE.clear()" not in src, (
            f"MT-515: {mod.__name__} must not flush every tenant on a "
            "single mutation — call ``_user_invalidate(user_id)`` instead"
        )
