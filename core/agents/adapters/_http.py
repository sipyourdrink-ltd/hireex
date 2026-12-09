"""Shared HTTP + audit helpers for the A-09 signal adapters.

One wrapper (``http_get``) owns the httpx + TokenBucket handshake, the
timeout behaviour, and the swallow-on-error policy. One audit helper
(``audit_fetch_failure``) writes the single ``signal_fetch_failed``
row the ticket specifies. Keeping both centralised here means the
adapter modules never repeat the same try/except boilerplate.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import structlog

from core.agents.budgets import TokenBucket
from core.sources.robots import RobotsDisallowed, ensure_allowed
from core.utils.user_agent import user_agent

if TYPE_CHECKING:
    from core.agents.state import GraphState

log = structlog.get_logger(__name__)

# Default per-domain throttle. The coordinator owns the tick-level
# HTTP ceiling; this bucket is a second smoother so a runaway adapter
# can't blow the domain quota on its own.
_DEFAULT_CAPACITY = 5
_DEFAULT_REFILL = 1.0


def default_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return the shared header bundle; callers may layer ``extra``.

    The User-Agent is the honest ``HireEx/<version>`` identifier plus
    the operator contact from ``HIREEX_HTTP__CONTACT`` when set (see
    :func:`core.utils.user_agent.user_agent`). Every adapter funnels
    through this so outbound identity stays consistent.
    """
    headers = {
        "User-Agent": user_agent(),
        "Accept-Language": "en-US,en;q=0.9",
    }
    if extra:
        headers.update(extra)
    return headers


def _bucket_key(state: GraphState, host: str) -> str:
    """Return the per-domain bucket key, scoped to ``state.user_id`` when set.

    MT-593: pre-fix, the agent token-bucket key was global per host, so
    one tenant's burst on a shared upstream domain silently degraded
    every other tenant's coordinator on the same domain. The coordinator
    now stamps ``state.user_id`` so the bucket gets a per-tenant
    namespace. ``None`` (legacy single-tenant boot path) keeps the
    unscoped key shape for back-compat.
    """
    user_id = getattr(state, "user_id", None)
    if user_id:
        return f"agent:ratelimit:user:{user_id}:domain:{host}"
    return f"agent:ratelimit:domain:{host}"


async def http_get(
    client: httpx.AsyncClient,
    url: str,
    *,
    state: GraphState,
    host: str,
    capacity: int = _DEFAULT_CAPACITY,
    refill: float = _DEFAULT_REFILL,
) -> httpx.Response | None:
    """GET ``url`` through the A-05 per-domain TokenBucket.

    Returns the raw :class:`httpx.Response` on any HTTP result (including
    4xx / 5xx so the adapter can audit the status code) and ``None`` on
    transport / timeout failure. Never raises — adapters must never
    crash the tick.
    """
    bucket = _resolve_bucket(state)
    if bucket is not None:
        try:
            await bucket.acquire(
                _bucket_key(state, host),
                capacity=capacity,
                refill_per_second=refill,
            )
        except Exception:  # pragma: no cover — bucket is best-effort
            log.warning("agent.signal.bucket_error", host=host, exc_info=True)

    try:
        # A robots.txt that disallows the path (or cannot be read) makes
        # the signal unavailable for this tick, like a refusal.
        await ensure_allowed(client, url, host)
    except RobotsDisallowed as exc:
        log.warning("agent.signal.robots_unavailable", host=host, reason=exc.reason)
        return None
    try:
        return await client.get(url)
    except (httpx.HTTPError, httpx.TimeoutException) as exc:
        log.warning(
            "agent.signal.http_error",
            host=host,
            url=url,
            exc=type(exc).__name__,
        )
        return None


async def http_post(
    client: httpx.AsyncClient,
    url: str,
    *,
    state: GraphState,
    host: str,
    json: dict[str, Any] | None = None,
    capacity: int = _DEFAULT_CAPACITY,
    refill: float = _DEFAULT_REFILL,
) -> httpx.Response | None:
    """POST twin of :func:`http_get` — same swallow-on-error contract."""
    bucket = _resolve_bucket(state)
    if bucket is not None:
        try:
            await bucket.acquire(
                _bucket_key(state, host),
                capacity=capacity,
                refill_per_second=refill,
            )
        except Exception:  # pragma: no cover — bucket is best-effort
            log.warning("agent.signal.bucket_error", host=host, exc_info=True)

    try:
        return await client.post(url, json=json)
    except (httpx.HTTPError, httpx.TimeoutException) as exc:
        log.warning(
            "agent.signal.http_error",
            host=host,
            url=url,
            exc=type(exc).__name__,
        )
        return None


async def audit_fetch_failure(
    state: GraphState,
    *,
    channel: str,
    status: int,
    url: str | None = None,
) -> None:
    """Write one ``signal_fetch_failed`` audit row, never raise.

    A-14 binds ``state.audit_log`` to a real :class:`AuditLog`; the
    scaffold leaves the attribute unset. Missing attribute is treated
    as a no-op so the adapters remain importable before A-14 lands.
    """
    audit = getattr(state, "audit_log", None)
    if audit is None:
        return
    try:
        await audit.write(
            event="signal_fetch_failed",
            ref_ids={"channel": channel, "status": status, "url": url},
        )
    except Exception:  # pragma: no cover — audit is best-effort here
        log.warning(
            "agent.signal.audit_write_failed",
            channel=channel,
            exc_info=True,
        )


def _resolve_bucket(state: GraphState) -> TokenBucket | None:
    """Pull the shared :class:`TokenBucket` off ``state`` if one is bound.

    A-14 wires ``state.token_bucket`` to the coordinator's bucket. The
    A-03 scaffold leaves it ``None`` so adapters fall through to an
    unthrottled fetch (the upstream httpx timeout still applies).
    """
    bucket = getattr(state, "token_bucket", None)
    if isinstance(bucket, TokenBucket):
        return bucket
    return None


__all__ = (
    "audit_fetch_failure",
    "default_headers",
    "http_get",
    "http_post",
)
