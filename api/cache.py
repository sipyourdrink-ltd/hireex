"""In-memory TTL cache for read-only API responses.

Used by ``GET /jobs`` (and any future read route that is safe to cache)
to shield the DB from repeated identical queries during dashboard
refresh bursts. The key is an ``md5`` digest over a sorted JSON dump of
the normalized query parameters; the value is the already-serialized
response body plus an insertion timestamp.

Design notes:

- Per-process tool. Redis / Memcached would add a deployment dependency
  for the multi-replica deploy (separate ticket, MT-212); for the
  single-replica pod the in-process cache is enough.
- TTL is intentionally short (30s by default). It pairs with TanStack
  Query's ``staleTime: 30_000`` on the web side — the UI stays responsive
  without thrashing Postgres.
- Write endpoints (``POST /jobs/*/action``, ``POST /rescore``, ``POST
  /settings``, ``POST /prompt/*``, ``POST /profile``) must NOT be routed
  through this cache; callers are responsible for wiring the cache only
  on idempotent read paths.
- **Per-tenant invariant (MT-92, MT-515):** every entry must include
  the actor's ``user_id`` in the cache key AND the same value as the
  ``owner`` tag on :meth:`TTLCache.set`. Mutation handlers MUST call
  :meth:`TTLCache.clear_for_user` (NOT :meth:`TTLCache.clear`) — the
  fleet-wide ``.clear()`` flushes every tenant's hot path on a single
  user's write, so one Free user's bulk-archive forces every Pro
  tenant to re-execute the full 30 K-row sort+count on the next poll.
  ``.clear()`` is reserved for tests and one-shot manual flushes.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any


class TTLCache:
    """Tiny in-memory TTL cache keyed by a stable request hash.

    Args:
        ttl_seconds: Cached entries older than this are treated as
            misses (and evicted on access). Defaults to 30 seconds.
    """

    def __init__(
        self,
        ttl_seconds: int = 30,
        maxsize: int = 1024,
    ) -> None:
        self.ttl = ttl_seconds
        self.maxsize = maxsize
        # MT-515: ``_store`` value carries ``(ts, body, owner)`` so a
        # mutation by one tenant can evict only that tenant's slice via
        # :meth:`clear_for_user` instead of nuking every other tenant's
        # hot path.
        self._store: dict[str, tuple[float, Any, str | None]] = {}

    @staticmethod
    def key(params: dict[str, Any]) -> str:
        """Return a stable ``md5`` hex digest over ``params``.

        Keys are sorted so that callers who rebuild the params dict in
        different insertion orders still land on the same cache entry.
        """
        payload = json.dumps(params, sort_keys=True, default=str).encode()
        return hashlib.md5(payload, usedforsecurity=False).hexdigest()

    def get(self, k: str) -> tuple[Any | None, bool]:
        """Return ``(body, True)`` on a live hit, ``(None, False)`` otherwise.

        Expired entries are evicted on access (lazy expiry; no background
        sweeper needed for a cache this small).
        """
        hit = self._store.get(k)
        if hit is None:
            return None, False
        ts, body, _owner = hit
        if time.time() - ts > self.ttl:
            self._store.pop(k, None)
            return None, False
        return body, True

    def set(self, k: str, body: Any, *, owner: str | None = None) -> None:
        """Store ``body`` under ``k`` with the current timestamp.

        MT-515: ``owner`` is an opaque per-tenant tag (typically the
        user_id) used by :meth:`clear_for_user` to evict only one
        tenant's slice on mutation. ``None`` means "global, no
        per-tenant invalidation possible".

        When ``maxsize`` is exceeded, evict the oldest entry first
        (insertion-ordered dict — Python 3.7+ guarantees ordering).
        """
        if k not in self._store and len(self._store) >= self.maxsize:
            oldest = next(iter(self._store), None)
            if oldest is not None:
                self._store.pop(oldest, None)
        self._store[k] = (time.time(), body, owner)

    def __len__(self) -> int:
        """Return the number of live entries (test + ops introspection)."""
        return len(self._store)

    def clear(self) -> None:
        """Drop every entry; intended for tests and manual invalidation."""
        self._store.clear()

    def delete(self, k: str) -> bool:
        """Drop a single entry by key. Returns ``True`` iff present.

        MT-92: callers should prefer per-key invalidation over
        :meth:`clear` so a write by one tenant does not flush every
        other tenant's hot path. Lazy expiry already handles staleness.
        """
        return self._store.pop(k, None) is not None

    def clear_for_user(self, user_id: str) -> int:
        """Drop every entry whose ``owner`` tag matches ``user_id`` (MT-515).

        Returns the number of evicted entries. Pre-MT-515 the only
        invalidation hook was :meth:`clear`, which nuked every other
        tenant's hot pages on a single user's mutation — one Free user
        marking "skipped" forced every Pro tenant to re-execute the
        full 30 K-row sort+count on the next poll. The owner tag was
        added on :meth:`set` so cache hits stay O(1) and only the
        eviction walk pays an O(N) per write call.
        """
        if not user_id:
            return 0
        keys_to_drop = [
            k for k, (_ts, _body, owner) in self._store.items() if owner == user_id
        ]
        for k in keys_to_drop:
            self._store.pop(k, None)
        return len(keys_to_drop)
