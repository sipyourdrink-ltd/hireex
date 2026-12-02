"""Rate-limited wrapper around :func:`provision_user_key` (incident MT-OR-LEAK).

Background
----------
On 2026-04-26 a leak was discovered in which a single user (UUID
``c25a33ae-…``) had accumulated 20+ identically-named OpenRouter sub-keys
(``hireex-c25a33ae``). Agent 1 owns the upstream idempotency fix; Agent 2
owns the cleanup script. This module is the third layer:

* **Defence-in-depth rate limit** — Redis-backed counter caps a user at
  ``_DEFAULT_MAX_PER_DAY`` (3) provision attempts per rolling 24h. The
  rate-limit is *not* the primary fix; it is a backstop so any
  regression in the idempotency check fails loudly instead of minting
  hundreds of orphan keys.
* **Caller-attribution log** — every successful create emits a
  structured ``or.key.created`` log line with the immediate caller's
  function/module name (one frame up). Operators grep this when a leak
  spike is detected; the immediate caller pins which code path is
  provisioning so we can patch the source.

The wrapper is intentionally a *thin* shim. The actual HTTP call, error
handling, and ``ProvisionedKey`` shape live in
:mod:`core.billing.openrouter` and remain untouched.
"""

from __future__ import annotations

import logging
import sys
from typing import Any
from uuid import UUID

from core.billing.openrouter import ProvisionedKey, provision_user_key

logger = logging.getLogger(__name__)


# Per-user create budget. Three covers: (1) initial provision, (2) one
# legitimate retry on a transient OR 5xx, (3) a churn/test-data buffer.
# Anything beyond this in 24h is operator-grade abnormal.
_DEFAULT_MAX_PER_DAY: int = 3

# 24h sliding window. Implemented with INCR + EXPIRE on first hit so
# the bucket auto-resets a full day after the first create — slightly
# less precise than a sorted-set sliding window but cheaper and good
# enough for a defence-in-depth limiter.
_WINDOW_SECONDS: int = 24 * 60 * 60

# Redis key prefix. Tenant-scoped by user_id so cross-user limits stay
# isolated. Prefix matches the existing ``or:*`` namespace already used
# by the OpenRouter cooldown / busy-lock helpers in
# :mod:`core.cache.redis_helper`.
_KEY_PREFIX: str = "or:provision_count"


class OpenRouterKeyCreateRateLimited(RuntimeError):
    """Raised when a user exceeds :data:`_DEFAULT_MAX_PER_DAY` creates / 24h.

    The message is intentionally low-noise (no PII beyond ``user_id``)
    because logger output for this class is loud-by-design — operators
    grep ``or.key.create_rate_limited`` to find the abuser/regression.
    """


def _redis_key(user_id: UUID | str) -> str:
    """Return the Redis bucket key for ``user_id``."""
    return f"{_KEY_PREFIX}:{user_id!s}"


def _resolve_caller_frame() -> tuple[str, str]:
    """Return ``(caller_func, caller_module)`` one frame above the caller.

    Stack walk:
      * frame 0: this helper
      * frame 1: :func:`create_user_key_rate_limited` (the wrapper)
      * frame 2: the actual call site we want to attribute

    Falls back to ``("?", "?")`` on any introspection failure so the log
    line is best-effort and never crashes the create path.
    """
    try:
        f = sys._getframe(2)
    except (ValueError, AttributeError):
        return "?", "?"
    func_name = getattr(f.f_code, "co_name", "?") or "?"
    module_name = f.f_globals.get("__name__", "?") or "?"
    return str(func_name), str(module_name)


async def _check_and_increment(user_id: UUID | str, *, max_per_day: int) -> int:
    """INCR the per-user counter; return current count (post-increment).

    MT-591: ``INCR + EXPIRE`` ship in a single ``redis.asyncio`` pipeline so
    a transient Redis flap can no longer leave the bucket without a TTL
    (which would silently lock the user out forever). Mirrors the
    pattern already shipped in :mod:`core.billing.caps`.

    Behaviour:
      * Redis unavailable → returns ``0`` (open-fail). The structured
        log emitted by the caller still records the create, and Agent
        1's idempotency check is the primary gate.
      * Every call → ``INCR + EXPIRE`` in one pipeline. EXPIRE is
        idempotent and refresh-safe; the rolling 24h window resets on
        first INCR and gets re-stamped on every subsequent call.
      * Count > ``max_per_day`` → caller raises
        :class:`OpenRouterKeyCreateRateLimited`.

    Args:
        user_id: UUID-like identifier for the user being provisioned.
        max_per_day: Soft ceiling; only used for log context.

    Returns:
        Post-increment counter value (``0`` when Redis is degraded).
    """
    # Local import — keeps the module import-cycle-free and lets test
    # fixtures monkeypatch ``core.cache.redis_helper.cache`` after
    # this module has been imported once.
    from core.cache.redis_helper import cache as _cache

    client = getattr(_cache, "client", None)
    connected = getattr(_cache, "connected", False)
    if client is None or not connected:
        logger.debug(
            "or.key.rate_limit.redis_unavailable user_id=%s — open-fail",
            user_id,
        )
        return 0

    key = _redis_key(user_id)
    try:
        # MT-591: pipeline INCR + EXPIRE atomically — a partial failure
        # before would leave the bucket immortal (no TTL). EXPIRE is
        # idempotent so refreshing on every call is cheap and safe.
        async with client.pipeline(transaction=False) as pipe:
            pipe.incr(key)
            pipe.expire(key, _WINDOW_SECONDS)
            results = await pipe.execute()
    except Exception:
        logger.warning(
            "or.key.rate_limit.incr_failed user_id=%s — open-fail",
            user_id,
            exc_info=True,
        )
        return 0

    return int(results[0]) if results else 0


async def _decrement_on_failure(user_id: UUID | str) -> None:
    """Roll back the rate-limit counter when ``provision_user_key`` raises.

    MT-591: pre-fix, three transient OR 5xx retries permanently locked
    the user out at 3/3 with zero keys minted. Now the counter only
    reflects calls that actually produced a key (or hit the cap).
    Best-effort: a Redis flap during DECR is logged but never raised —
    a phantom slot is far less harmful than a failed-create user lockout.
    """
    from core.cache.redis_helper import cache as _cache

    client = getattr(_cache, "client", None)
    connected = getattr(_cache, "connected", False)
    if client is None or not connected:
        return

    key = _redis_key(user_id)
    try:
        await client.decr(key)
    except Exception:
        logger.warning(
            "or.key.rate_limit.decr_failed user_id=%s key=%s",
            user_id,
            key,
            exc_info=True,
        )


async def create_user_key_rate_limited(
    user_id: UUID | str,
    email: str,
    *,
    limit_usd: float | None = None,
    user: Any | None = None,
    timeout: float = 10.0,
    max_per_day: int = _DEFAULT_MAX_PER_DAY,
) -> ProvisionedKey:
    """Rate-limited proxy to :func:`provision_user_key` (3 / user / 24h).

    On every call we:
      1. INCR a Redis counter ``or:provision_count:{user_id}``; raise
         :class:`OpenRouterKeyCreateRateLimited` when it exceeds
         ``max_per_day``.
      2. Call the underlying ``provision_user_key`` (untouched — Agent 1
         owns idempotency).
      3. Emit ``or.key.created`` with the immediate caller's
         function + module so leak spikes are attributable.

    Args:
        user_id: UUID-shaped user identifier.
        email: Forwarded to the underlying create. Informational only.
        limit_usd: Optional explicit USD spend cap. Forwarded.
        user: Optional User-shaped object for cost-guard lookups.
        timeout: HTTP timeout in seconds for the OR Management API call.
        max_per_day: Per-user create cap inside the 24h window.

    Returns:
        :class:`ProvisionedKey` from the wrapped call.

    Raises:
        OpenRouterKeyCreateRateLimited: Counter exceeded ``max_per_day``.
        OpenRouterManagementError: Propagated from the wrapped call.
    """
    count = await _check_and_increment(user_id, max_per_day=max_per_day)
    if count > max_per_day:
        # LOUD log — operators grep this token to find regressions.
        logger.error(
            "or.key.create_rate_limited user_id=%s count=%d cap=%d window_s=%d",
            user_id,
            count,
            max_per_day,
            _WINDOW_SECONDS,
        )
        raise OpenRouterKeyCreateRateLimited(
            f"OpenRouter key creation rate-limited: user_id={user_id} "
            f"count={count} cap={max_per_day} per {_WINDOW_SECONDS}s",
        )

    caller_func, caller_module = _resolve_caller_frame()
    logger.info(
        "or.key.created user_id=%s caller_func=%s caller_file=%s count=%d",
        user_id,
        caller_func,
        caller_module,
        count,
    )

    # Delegate to the canonical create. This call is owned by Agent 1
    # and intentionally untouched here — the wrapper is observability +
    # rate-limit only.
    #
    # MT-591: roll back the counter on raise so transient OR 5xx retries
    # do not silently consume the user's daily budget. Pre-fix, three
    # network blips locked the user out at 3/3 with zero keys minted.
    try:
        return await provision_user_key(
            user_id,
            email,
            limit_usd=limit_usd,
            user=user,
            timeout=timeout,
        )
    except Exception:
        await _decrement_on_failure(user_id)
        raise


__all__ = [
    "OpenRouterKeyCreateRateLimited",
    "create_user_key_rate_limited",
]
