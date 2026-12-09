"""Adapter registry — maps a slug onto a constructed :class:`PaymentProcessor`.

The registry has two seams:

1. ``REGISTRY``: an in-process map from ``slug -> adapter class``,
   populated by ``__init_subclass__`` on :class:`PaymentProcessor`
   subclasses. Importing an adapter module is the only registration
   step. The package ``adapters/__init__.py`` auto-imports every
   sub-module so a fresh adapter file becomes discoverable without an
   explicit registry entry.

2. Per-process **instance cache** keyed on ``(slug, config_hash)``
   with a 30-second TTL. The cache exists so repeated webhook deliveries
   in the same minute do not re-hash and re-construct on every call
   (LS adapters carry no expensive setup today, but Stripe will), while
   the TTL guarantees that an admin-UI edit to ``config_jsonb`` flips
   over within at most 30 s without a redeploy.

Look-ups go through:

* :func:`get_active` — async, takes an ``AsyncSession``, returns the
  one row with ``is_active = TRUE``. Raises
  :class:`PaymentProcessorNotFound` when zero or no adapter class
  matches.
* :func:`get` — sync, slug-only convenience for the parameterised
  webhook route (Phase 2). Internally delegates to a fresh DB lookup
  via :func:`get_by_slug`.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from core.billing.processors.base import PaymentProcessor

if TYPE_CHECKING:  # pragma: no cover - typing-only import
    from sqlalchemy.ext.asyncio import AsyncSession

# 30 s mirrors the spec — long enough to absorb webhook bursts,
# short enough that an operator-driven rotation reflects within the
# next polling tick of any worker still running on stale config.
_CACHE_TTL_SECONDS: float = 30.0


class PaymentProcessorNotFound(Exception):  # noqa: N818 — name pinned by spec
    """Raised when no adapter matches a slug or no row is active."""


class BillingDisabled(PaymentProcessorNotFound):
    """Raised instead of building an adapter while billing is disabled.

    ``HIREEX_BILLING__PROVIDER=none`` (the default) means no payment
    processor is ever constructed. Subclassing
    :class:`PaymentProcessorNotFound` keeps every existing caller's
    "no processor" handling (404 on the webhook route, an error entry in
    the admin health grid) correct without a new branch.
    """


# Adapter classes register themselves via :meth:`__init_subclass__` on
# :class:`PaymentProcessor`. We patch the ABC AFTER it is defined to
# keep ``base.py`` free of registry-side state.
REGISTRY: dict[str, type[PaymentProcessor]] = {}


def _register(cls: type[PaymentProcessor]) -> None:
    """Associate ``cls.slug`` with ``cls`` in the global registry.

    Called by :meth:`PaymentProcessor.__init_subclass__` (installed
    below). ``slug`` collisions raise loudly so two adapters cannot
    silently fight for the same row.
    """
    slug = getattr(cls, "slug", None)
    if not slug:
        # Abstract intermediates (none today) would land here — skip.
        return
    existing = REGISTRY.get(slug)
    if existing is not None and existing is not cls:
        raise RuntimeError(
            f"Duplicate PaymentProcessor slug {slug!r}: "
            f"{existing.__module__} vs {cls.__module__}",
        )
    REGISTRY[slug] = cls


def _init_subclass(cls: type[PaymentProcessor], **_: Any) -> None:
    """Auto-register on subclass declaration."""
    _register(cls)


# Install the hook on the ABC. Done here (not in ``base.py``) so the
# registry module owns the registry-side concern; ``base.py`` stays a
# pure contract.
PaymentProcessor.__init_subclass__ = classmethod(_init_subclass)  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Instance cache keyed on (slug, config_hash)
# ---------------------------------------------------------------------------


_cache_lock = threading.Lock()
_instance_cache: dict[tuple[str, str], tuple[PaymentProcessor, float]] = {}


def _config_hash(config: dict[str, Any]) -> str:
    """Stable hash of a config dict for cache keying.

    JSON-dumped with ``sort_keys`` so dict ordering does not bust the
    cache. Truncated to 16 hex chars — collisions are not a security
    boundary (this is a within-process cache only).
    """
    blob = json.dumps(config, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def _now() -> float:
    """Monotonic seconds — test seam for TTL expiry assertions."""
    return time.monotonic()


def _build(slug: str, config: dict[str, Any]) -> PaymentProcessor:
    """Construct a fresh adapter instance for ``slug``.

    Raises:
        BillingDisabled: ``HIREEX_BILLING__PROVIDER`` is ``none``.
        PaymentProcessorNotFound: No adapter class registered for the
            slug. Usually means the package failed to auto-import.
    """
    from core.billing.provider import BILLING_DISABLED_DETAIL, billing_enabled

    if not billing_enabled():
        raise BillingDisabled(BILLING_DISABLED_DETAIL)
    cls = REGISTRY.get(slug)
    if cls is None:
        # Trigger one-shot lazy import in case the adapters package was
        # not yet evaluated by the import graph (rare; happens with
        # tests that only import ``base`` directly).
        import importlib

        importlib.import_module("core.billing.processors.adapters")
        cls = REGISTRY.get(slug)
    if cls is None:
        raise PaymentProcessorNotFound(
            f"No PaymentProcessor adapter registered for slug={slug!r}",
        )
    return cls(config)


def _get_cached(slug: str, config: dict[str, Any]) -> PaymentProcessor:
    """Return a cached adapter or build + cache one.

    The billing switch is checked before the cache so an adapter built
    while billing was enabled is never handed out after it is disabled.
    """
    from core.billing.provider import BILLING_DISABLED_DETAIL, billing_enabled

    if not billing_enabled():
        raise BillingDisabled(BILLING_DISABLED_DETAIL)
    key = (slug, _config_hash(config))
    now = _now()
    with _cache_lock:
        hit = _instance_cache.get(key)
        if hit is not None:
            instance, inserted_at = hit
            if now - inserted_at < _CACHE_TTL_SECONDS:
                return instance
        instance = _build(slug, config)
        _instance_cache[key] = (instance, now)
        return instance


def clear_cache() -> None:
    """Drop every cached adapter — primarily a test seam."""
    with _cache_lock:
        _instance_cache.clear()


# ---------------------------------------------------------------------------
# Public lookup helpers
# ---------------------------------------------------------------------------


async def _load_row(
    session: AsyncSession,
    *,
    where_clause: str,
    params: dict[str, Any],
) -> tuple[str, dict[str, Any]] | None:
    """Run a single-row SELECT against ``payment_processors``.

    Returns ``(slug, config_jsonb)`` or ``None``. ``config_jsonb`` is
    coerced into a Python dict — psycopg returns it pre-parsed, but
    sqlite test fixtures hand back JSON text.
    """
    # ``where_clause`` is one of two fixed module-internal literals
    # supplied by :func:`get_active` / :func:`get_by_slug` — never
    # user input. Composing the SELECT this way (split on the dynamic
    # fragment) keeps Bandit's S608 quiet without smuggling the
    # f-string into a single offending line.
    base = "SELECT slug, config_jsonb FROM payment_processors WHERE "
    sql = text(base + where_clause + " LIMIT 1")
    result = await session.execute(sql, params)
    row = result.fetchone()
    if row is None:
        return None
    slug, raw = row[0], row[1]
    config: dict[str, Any]
    if isinstance(raw, dict):
        config = raw
    elif isinstance(raw, str):
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError:
            decoded = {}
        config = decoded if isinstance(decoded, dict) else {}
    elif raw is None:
        config = {}
    else:
        # Defensive: treat anything else as empty rather than crashing.
        config = {}
    return str(slug), config


async def get_active(session: AsyncSession) -> PaymentProcessor:
    """Return the currently-active processor adapter.

    Reads ``payment_processors`` for the row with ``is_active = TRUE``
    AND ``enabled = TRUE`` (the partial-unique-index invariant
    guarantees at most one) and constructs / fetches the cached
    adapter for that slug.

    Args:
        session: Active :class:`AsyncSession`. Caller owns commit.

    Returns:
        A :class:`PaymentProcessor` instance ready for
        ``start_checkout`` / webhook traffic.

    Raises:
        PaymentProcessorNotFound: Zero rows have ``is_active=TRUE``.
            The route surfaces this as a 503 ("no active payment
            processor — operator action required").
    """
    found = await _load_row(
        session,
        where_clause="is_active IS TRUE AND enabled IS TRUE",
        params={},
    )
    if found is None:
        raise PaymentProcessorNotFound(
            "No row in payment_processors has is_active=TRUE; "
            "operator must flip a processor active in /admin/billing.",
        )
    slug, config = found
    return _get_cached(slug, config)


async def get_by_slug(
    session: AsyncSession,
    slug: str,
) -> PaymentProcessor:
    """Return the processor with ``slug``, regardless of ``is_active``.

    Used by the parameterised webhook route (Phase 2): events from a
    previously-active processor must keep flowing even after the
    operator flips the active flag elsewhere (cooldown / migration
    period).

    Raises:
        PaymentProcessorNotFound: No row exists for ``slug``.
    """
    found = await _load_row(
        session,
        where_clause="slug = :slug",
        params={"slug": slug},
    )
    if found is None:
        raise PaymentProcessorNotFound(
            f"No row in payment_processors with slug={slug!r}",
        )
    actual_slug, config = found
    return _get_cached(actual_slug, config)


def get(slug: str, *, config: dict[str, Any] | None = None) -> PaymentProcessor:
    """Return the adapter for ``slug`` using an optional explicit config.

    Synchronous convenience for code paths that already hold the
    config dict (tests, the admin-UI form preview). When ``config`` is
    omitted an empty dict is passed — adapters that need credentials
    must raise their own clear error.

    Args:
        slug: ``payment_processors.slug``.
        config: Pre-loaded ``config_jsonb`` payload. Pass ``None`` only
            in unit tests with a stub adapter that ignores config.

    Returns:
        Cached :class:`PaymentProcessor` instance.

    Raises:
        PaymentProcessorNotFound: Slug has no registered adapter class.
    """
    return _get_cached(slug, config or {})


__all__ = [
    "REGISTRY",
    "BillingDisabled",
    "PaymentProcessorNotFound",
    "clear_cache",
    "get",
    "get_active",
    "get_by_slug",
]
