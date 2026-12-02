"""OpenRouter Management API client (MT-16).

Per-user API key provisioning, revocation, limit-bumping, and per-call
cost lookup. The master key (``Settings.openrouter.management_key``)
authenticates every request. Verified working 2026-04-25 against the
live OpenRouter endpoint.

All four wrappers are coroutine-friendly, retry-naive (callers that
need retries wrap with :class:`tenacity.AsyncRetrying` themselves), and
fail-soft semantics live one layer above (see
:func:`api.deps.auth.get_current_user` for the first-login provision
hook that swallows ``OpenRouterManagementError``).

Endpoints (auth: ``Authorization: Bearer <management_key>``):

* ``POST   /api/v1/keys``                — create per-user key.
* ``DELETE /api/v1/keys/{hash}``         — revoke per-user key.
* ``PATCH  /api/v1/keys/{hash}``         — bump per-user limit.
* ``GET    /api/v1/generation/{id}``     — authoritative cost in USD.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any
from uuid import UUID

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from core.config import get_settings
from core.llm.safe_log import redact

logger = logging.getLogger(__name__)


class OpenRouterManagementError(RuntimeError):
    """Raised when the OR Management API returns a non-2xx response.

    MT-185: every message is run through :func:`core.llm.safe_log.redact`
    in the constructor so even a downstream ``logger.exception(...)`` or
    ``repr(exc)`` cannot leak a freshly-minted ``sk-or-v1-…`` token that
    OR may have echoed back inside an error envelope.
    """

    def __init__(self, message: str = "") -> None:
        super().__init__(redact(message))


@dataclass(frozen=True, slots=True)
class ProvisionedKey:
    """Result of :func:`provision_user_key` — the only call that returns
    the full secret token (OR's API surfaces it ONCE, in the create
    response only)."""

    key_hash: str
    full_key: str
    label: str


def _headers() -> dict[str, str]:
    """Build the auth header for OR Management API calls.

    Raises:
        OpenRouterManagementError: When the master key is empty (caller
            should treat this as a hard outage and fall back to the
            legacy shared key path).
    """
    cfg = get_settings().openrouter
    if not cfg.management_key:
        raise OpenRouterManagementError(
            "OPENROUTER_MANAGEMENT_KEY not configured",
        )
    return {
        "Authorization": f"Bearer {cfg.management_key}",
        "Content-Type": "application/json",
    }


def _base() -> str:
    """Return the OR Management API base URL (trailing-slash trimmed)."""
    return get_settings().openrouter.base_url.rstrip("/")


def label_for_user(user_id: UUID | str) -> str:
    """Return the canonical OR sub-key ``name`` for ``user_id``.

    Stable per-user formula so any provision attempt for the same user
    produces the same label. The ``hireex-u-`` prefix marks v2 labels
    (post-MT-413 leak fix); pre-MT-413 labels of the form
    ``hireex-{uid32}`` (full hex, no separator) are still recognised
    by :func:`find_key_by_user` for adoption so existing keys are not
    orphaned by the rename.

    MT-936: the truncated ``hireex-{uid8}`` shape was dropped — 32-bit
    prefix entropy collides ~50% after ~65k users (birthday bound) and
    a stale orphan with the same 8-char prefix could be cross-tenant
    adopted onto a fresh user's row.
    """
    uid_hex = str(user_id).replace("-", "")
    return f"hireex-u-{uid_hex}"


def _legacy_labels(user_id: UUID | str) -> tuple[str, ...]:
    """Pre-MT-413 label shapes still in flight on the OR account.

    MT-936: returns the FULL-UUID shape only. The historical 8-char-
    prefix tuple element (``hireex-{uid_hex[:8]}``) was dropped on
    2026-04-30 after a near-collision in prod (orphan ``hireex-c25a33ae``
    + a fresh user UUID starting ``c25a33ae-…``); 32-bit entropy is
    cross-tenant unsafe and the canonical adopter must mint a fresh
    key rather than walk onto someone else's orphan.
    """
    uid_hex = str(user_id).replace("-", "")
    return (f"hireex-{uid_hex}",)


async def provision_user_key(
    user_id: UUID | str,
    email: str,
    *,
    limit_usd: float | None = None,
    user: Any | None = None,
    timeout: float = 10.0,
) -> ProvisionedKey:
    """Create a new OR API key bound to ``user_id`` with a plan-derived cap.

    ``POST /api/v1/keys`` with body ``{"name": "hireex-u-<uid_hex>",
    "limit": x}``. Stores ``key_hash`` (the public 12-char audit
    handle) and ``label``; the full ``key`` token is returned ONCE —
    callers must persist it encrypted at rest, or use the master key
    for cost lookups (the cross-key allowance on
    ``/api/v1/generation/{id}`` is the v1 path).

    MT-23: ``limit_usd`` now defaults to whatever
    :func:`core.billing.cost_guard.compute_user_or_limit` returns for
    ``user`` (Free → $0). Callers can still pass an explicit override
    for tests / migration scripts. Passing neither ``user`` nor
    ``limit_usd`` falls back to ``$0`` — the safest default ("when in
    doubt, structural lock").

    Args:
        user_id: UUID-shaped identifier; used in the OR key ``name``.
        email: User email — *informational only*, currently unused by
            the OR endpoint but kept as a positional for audit clarity.
        limit_usd: Optional explicit per-key spend cap (USD). When
            ``None``, derived from ``user`` via the cost guard.
        user: Optional User-shaped object passed through to the cost
            guard. When ``None`` and ``limit_usd`` is also ``None``,
            the limit defaults to ``$0`` (structural lock).
        timeout: HTTP timeout in seconds.

    Returns:
        :class:`ProvisionedKey` carrying the public hash, the full key
        (returned once), and the ``hireex-<uid_short>`` label.

    Raises:
        OpenRouterManagementError: On any non-2xx response.
    """
    if limit_usd is None:
        if user is not None:
            # Local import — cost_guard imports openrouter; the runtime
            # call path is one-direction so the deferral keeps the
            # module-level imports cycle-free.
            from core.billing.cost_guard import compute_user_or_limit

            limit_usd = float(compute_user_or_limit(user)) / 100.0
        else:
            limit_usd = 0.0

    # MT-413: route the label through the canonical helper so the
    # auth-dep adoption path, the legacy-shape recogniser, and the
    # cleanup script all share one source of truth. Pre-MT-84 ``hireex-
    # {uid8}`` (8-char prefix) still leaks observed in prod (20+ keys
    # under one label) — adoption is handled in
    # :func:`find_key_by_user`; new mints only ever use the v2 prefix.
    name = label_for_user(user_id)
    payload: dict[str, Any] = {"name": name, "limit": float(limit_usd)}
    _ = email
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            f"{_base()}/keys",
            headers=_headers(),
            json=payload,
        )
    if resp.status_code >= 400:
        raise OpenRouterManagementError(
            f"OR keys.create failed: {resp.status_code} {redact(resp.text[:200])}",
        )
    body = resp.json()
    data = body.get("data") or body
    full_key = data.get("key") or ""
    key_hash = data.get("hash") or data.get("key_hash") or ""
    label = data.get("name") or name
    if not full_key or not key_hash:
        # ``body!r`` would otherwise echo the freshly-minted key on a
        # malformed-but-200 response — redact() runs in the constructor
        # too but explicit pre-redact keeps the contract obvious.
        raise OpenRouterManagementError(
            f"OR keys.create missing key/hash: {redact(repr(body))}",
        )
    logger.info(
        "openrouter.key.provisioned user_id=%s hash=%s limit=%s",
        user_id,
        key_hash[:12],
        limit_usd,
    )
    return ProvisionedKey(
        key_hash=str(key_hash),
        full_key=str(full_key),
        label=str(label),
    )


async def get_key(
    key_hash: str,
    *,
    timeout: float = 10.0,
) -> dict[str, Any] | None:
    """Look up an OR sub-key by hash (idempotent OR-side liveness check).

    ``GET /api/v1/keys/{hash}``. Returns the parsed ``data`` payload
    on 200, ``None`` on 404 (key was revoked / deleted out-of-band).

    Used by the auth-dep provision guard (MT-413): before treating a
    DB-stored ``openrouter_key_hash`` as authoritative we ask OR
    whether the key still exists. A 404 means the row points at a
    cleanup-script tombstone and we must re-provision (or adopt
    a different live key under the same user label).

    Args:
        key_hash: Public hash returned by :func:`provision_user_key`.
        timeout: HTTP timeout in seconds.

    Returns:
        The OR ``data`` dict (``hash``, ``name``, ``limit``, ``usage``,
        …) when the key is alive; ``None`` when OR returns 404.

    Raises:
        OpenRouterManagementError: On any non-2xx, non-404 response.
    """
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(
            f"{_base()}/keys/{key_hash}",
            headers=_headers(),
        )
    if resp.status_code == 404:
        return None
    if resp.status_code >= 400:
        raise OpenRouterManagementError(
            f"OR keys.get failed: {resp.status_code} {redact(resp.text[:200])}",
        )
    body = resp.json()
    data = body.get("data") or body
    if not isinstance(data, dict):
        return None
    return data


async def find_key_by_user(
    user_id: UUID | str,
    *,
    timeout: float = 10.0,
    page_size: int = 100,
    max_pages: int = 20,
) -> dict[str, Any] | None:
    """Return the most-recent OR sub-key whose ``name`` matches ``user_id``.

    Pages ``GET /api/v1/keys`` and matches against the canonical v2
    label AND every legacy shape (:func:`_legacy_labels`). Used by the
    auth-dep adoption path (MT-413): if the DB row says NULL but a
    live OR key already exists for the user (DB→OR drift, prior
    leaks, manual reset), we ADOPT it instead of POSTing a new one
    and growing the leak.

    The "most recent" tiebreaker is the ``created_at`` field returned
    by OR (descending). When OR omits the field we fall back to
    list-encounter order (ascending), so the earliest-paginated key
    wins — which lines up with OR's API ordering.

    Args:
        user_id: UUID-shaped user id to match against the key label.
        timeout: HTTP timeout per page.
        page_size: Page size for the list call.
        max_pages: Hard ceiling so a misbehaving account cannot
            stall the auth dep.

    Returns:
        The matching OR ``data`` dict, or ``None`` when no key exists.

    Raises:
        OpenRouterManagementError: On any non-2xx response.
    """
    canonical = label_for_user(user_id)
    legacy = set(_legacy_labels(user_id))
    candidates: list[dict[str, Any]] = []

    async with httpx.AsyncClient(timeout=timeout) as client:
        offset = 0
        for _ in range(max_pages):
            resp = await client.get(
                f"{_base()}/keys",
                headers=_headers(),
                params={"offset": offset, "limit": page_size},
            )
            if resp.status_code >= 400:
                raise OpenRouterManagementError(
                    f"OR keys.list failed: {resp.status_code} "
                    f"{redact(resp.text[:200])}",
                )
            body = resp.json()
            page = body.get("data") or []
            if not isinstance(page, list) or not page:
                break
            for raw in page:
                if not isinstance(raw, dict):
                    continue
                name = str(raw.get("name") or "")
                if name == canonical or name in legacy:
                    candidates.append(raw)
            if len(page) < page_size:
                break
            offset += len(page)

    if not candidates:
        return None
    # Newest-first: prefer canonical-label matches, then by created_at.
    candidates.sort(
        key=lambda d: (
            0 if str(d.get("name") or "") == canonical else 1,
            -_iso_to_epoch(str(d.get("created_at") or "")),
        ),
    )
    return candidates[0]


def _iso_to_epoch(iso: str) -> float:
    """Best-effort ISO-8601 → epoch float; ``0.0`` on parse failure."""
    if not iso:
        return 0.0
    try:
        from datetime import datetime

        # OR returns ``2026-04-26T22:14:27.000Z`` style.
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return 0.0


async def revoke_key(key_hash: str, *, timeout: float = 10.0) -> None:
    """Revoke an OR per-user key (idempotent on 404).

    Args:
        key_hash: Public 12-char hash returned by :func:`provision_user_key`.
        timeout: HTTP timeout in seconds.

    Raises:
        OpenRouterManagementError: On any non-2xx, non-404 response.
    """
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.delete(
            f"{_base()}/keys/{key_hash}",
            headers=_headers(),
        )
    if resp.status_code in (200, 204, 404):
        logger.info(
            "openrouter.key.revoked hash=%s status=%s",
            key_hash,
            resp.status_code,
        )
        return
    raise OpenRouterManagementError(
        f"OR keys.delete failed: {resp.status_code} {redact(resp.text[:200])}",
    )


async def set_user_limit(
    key_hash: str,
    limit_usd: float,
    *,
    timeout: float = 10.0,
) -> None:
    """Set the OR per-user spend cap (used after a wallet top-up).

    ``PATCH /api/v1/keys/{hash}`` with ``{"limit": <usd>}``.

    Raises:
        OpenRouterManagementError: On any non-2xx response.
    """
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.patch(
            f"{_base()}/keys/{key_hash}",
            headers=_headers(),
            json={"limit": float(limit_usd)},
        )
    if resp.status_code >= 400:
        raise OpenRouterManagementError(
            f"OR keys.patch failed: {resp.status_code} {redact(resp.text[:200])}",
        )
    logger.info(
        "openrouter.key.limit_set hash=%s limit=%s",
        key_hash,
        limit_usd,
    )


async def _fetch_generation_cost_once(
    or_generation_id: str,
    *,
    timeout: float = 10.0,
) -> int:
    """Inner one-shot lookup for :func:`fetch_generation_cost`."""
    from math import ceil

    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(
            f"{_base()}/generation/{or_generation_id}",
            headers=_headers(),
        )
    if resp.status_code >= 400:
        raise OpenRouterManagementError(
            f"OR generation.get failed: {resp.status_code} {redact(resp.text[:200])}",
        )
    body = resp.json()
    data = body.get("data") or body
    raw = data.get("total_cost")
    if raw is None:
        raise OpenRouterManagementError(
            f"OR generation.get missing total_cost: {redact(repr(body))}",
        )
    try:
        usd = float(raw)
    except (TypeError, ValueError) as exc:
        raise OpenRouterManagementError(
            f"OR generation.get bad total_cost {redact(repr(raw))}",
        ) from exc
    return ceil(usd * 100.0) if usd > 0 else 0


async def fetch_generation_cost(
    or_generation_id: str,
    *,
    timeout: float = 10.0,
) -> int:
    """Look up authoritative cost for an OR generation, return cents (rounded UP).

    ``GET /api/v1/generation/{id}`` returns ``{"data": {..., "total_cost":
    <usd>}}`` (USD as a float). We multiply by 100 and round UP to the
    next whole cent so the wallet ledger never under-counts.

    MT-87: wrapped in a 3-attempt exponential backoff so a single
    transient OR 5xx / rate-limit no longer collapses the cost lookup
    to ``None`` (which then made the wallet fall back to a rounded-down
    catalog rack rate of 0¢ — silent revenue under-count + cost-canary
    blindness). The retries are short (≤2 s wall-clock total) and the
    callers all run async-from-the-event-loop so blocking is not a risk.

    Args:
        or_generation_id: The ``id`` from the OR completion response.
        timeout: HTTP timeout PER attempt in seconds.

    Returns:
        Authoritative cost in USD-cents, rounded UP.

    Raises:
        OpenRouterManagementError: After 3 consecutive failures.
    """
    # MT-981: ``reraise=True`` so tenacity surfaces the underlying
    # :class:`OpenRouterManagementError` to the caller instead of wrapping
    # it in ``tenacity.RetryError``. Pre-fix the wrapper leaked through
    # ``score_and_persist_with_wallet``'s ``except OpenRouterManagementError``
    # branch and aborted the score-persist transaction post-LLM-success
    # — every paid scoring call quietly rolled back when OR's
    # ``GET /generation/{id}`` returned a 404 (eventual-consistency race
    # post-completion). The function's docstring promises
    # ``OpenRouterManagementError`` after 3 failures; with ``reraise=False``
    # the post-loop ``raise last_exc`` was dead code.
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.2, min=0.2, max=1.5),
        retry=retry_if_exception_type(OpenRouterManagementError),
        reraise=True,
    ):
        with attempt:
            return await _fetch_generation_cost_once(
                or_generation_id,
                timeout=timeout,
            )
    # Unreachable — AsyncRetrying always either returns or raises — but
    # keep the structural fall-through for the type checker.
    raise OpenRouterManagementError(
        "OR generation.get exhausted retries with no captured exception",
    )


__all__ = [
    "OpenRouterManagementError",
    "ProvisionedKey",
    "fetch_generation_cost",
    "find_key_by_user",
    "get_key",
    "label_for_user",
    "provision_user_key",
    "revoke_key",
    "set_user_limit",
]
