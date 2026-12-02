"""MT-31: Dynamic free-tier model pool with daily health-gated refresh.

Maintains a ``free_pool_cache`` DB key containing up to 3 healthy
``:free`` slugs sourced from OR's weekly-popularity endpoint. Falls back
to the three hardcoded CATALOG slugs when the cache is stale (>48 h) or
absent (first boot).

The health probe fires a 1-token strict-JSON call per slug and accepts
only responses that:
  * complete in ≤ 5 s,
  * return valid JSON (no scratchpad / thinking-aloud),
  * had no 4xx status,
  * carry ``is_byok=false`` in the OR model catalog metadata.

The runtime client wiring (``{models: pool[0:3]}`` array routing) lives
in MT-28's ``core/llm/openrouter_client.py``; this module is only the
resolver + refresh job.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
import logging
from typing import TYPE_CHECKING, Any

import httpx

from core.billing.pricing import CATALOG
from core.config import get_settings

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# OR endpoint — max_price=0 gives only 100 % free (non-BYOK) slugs.
_OR_FREE_MODELS_URL = (
    "https://openrouter.ai/api/frontend/models/find?order=top-weekly&max_price=0"
)

# Strict-JSON system prompt used in the 1-token health probe.
_PROBE_SYSTEM = (
    "You must respond with valid JSON only. No prose, no code fences, "
    'no scratchpad. Reply exactly: {"ok":true}'
)
_PROBE_USER = "ping"

# Cache staleness threshold — fall back to CATALOG beyond this.
_STALE_AFTER: timedelta = timedelta(hours=48)

# Maximum slugs to probe from the top-weekly list.
_PROBE_LIMIT: int = 15

# Target pool size.
_POOL_SIZE: int = 3

# Probe timeout per slug (seconds).
_PROBE_TIMEOUT: float = 5.0

# MT-564: cap on concurrent in-flight probes per refresh run. Worst-case
# 75 s serial walk on a 15-slug sweep with every probe at the 5 s
# timeout becomes ~25 s with 3-way parallelism — well inside the
# scheduler's advisory-lock window so a stuck refresh cannot trip
# double-execution on a sibling replica.
_PROBE_CONCURRENCY: int = 3

# DB key used in ``free_pool_cache``.
_CACHE_KEY = "free_top_3"

# Hardcoded fallback — current CATALOG free slugs (MT-31 hand-off point).
_FALLBACK_SLUGS: list[str] = [
    slug for slug, entry in CATALOG.items() if entry.charged_cents_per_call == 0
]


# ---------------------------------------------------------------------------
# Cache read / write (raw SQL — no ORM dependency; mirrors scheduler style)
# ---------------------------------------------------------------------------


async def _read_cache(session: AsyncSession) -> tuple[list[str], datetime | None]:
    """Return ``(slugs, refreshed_at)`` from ``free_pool_cache``, or ``([], None)``."""
    from sqlalchemy import text

    try:
        result = await session.execute(
            text(
                "SELECT slugs, refreshed_at "
                "FROM free_pool_cache WHERE key = :k LIMIT 1",
            ),
            {"k": _CACHE_KEY},
        )
        row = result.first()
    except Exception as exc:
        # Table may not exist on first boot before migration runs.
        log.warning("free_pool.cache_read_failed err=%s", exc)
        return [], None

    if row is None:
        return [], None

    slugs_raw, refreshed_at = row
    slugs: list[str] = (
        json.loads(slugs_raw) if isinstance(slugs_raw, str) else list(slugs_raw)
    )
    return slugs, refreshed_at


async def _write_cache(session: AsyncSession, slugs: list[str]) -> None:
    """Upsert the cache row.

    MT-153: do NOT commit here. The maintenance scheduler wraps the
    body in ``with_advisory_lock`` which is a single transaction by
    design — committing mid-body releases ``pg_try_advisory_xact_lock``
    and lets a sibling replica race the same job (double-debit on the
    OR probe burst). The wrapper's ``get_maintenance_session`` does the
    final commit on context exit.
    """
    from sqlalchemy import text

    await session.execute(
        text(
            "INSERT INTO free_pool_cache (key, slugs, refreshed_at) "
            "VALUES (:k, :s, :ts) "
            "ON CONFLICT (key) DO UPDATE "
            "  SET slugs = EXCLUDED.slugs, "
            "      refreshed_at = EXCLUDED.refreshed_at",
        ),
        {
            "k": _CACHE_KEY,
            "s": json.dumps(slugs),
            "ts": datetime.now(UTC),
        },
    )


# ---------------------------------------------------------------------------
# Public resolver
# ---------------------------------------------------------------------------


async def get_free_pool(session: AsyncSession) -> list[str]:
    """Return up to 3 healthy ``:free`` slugs in popularity-order.

    Reads from ``free_pool_cache``. Falls back to the hardcoded CATALOG
    triple when the cache is stale (> 48 h) or empty (first boot).

    Args:
        session: An active async SQLAlchemy session.

    Returns:
        List of 1–3 OpenRouter model slug strings.
    """
    slugs, refreshed_at = await _read_cache(session)

    if slugs and refreshed_at:
        age = datetime.now(UTC) - (
            refreshed_at if refreshed_at.tzinfo else refreshed_at.replace(tzinfo=UTC)
        )
        if age <= _STALE_AFTER:
            log.debug(
                "free_pool.cache_hit slugs=%s age_h=%.1f",
                slugs,
                age.total_seconds() / 3600,
            )
            return slugs

    log.info("free_pool.cache_miss_or_stale using_fallback=%s", _FALLBACK_SLUGS)
    return list(_FALLBACK_SLUGS)


# ---------------------------------------------------------------------------
# OR catalog fetch
# ---------------------------------------------------------------------------


async def _fetch_or_top_free(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """Return the raw model list from the OR weekly-free endpoint.

    Args:
        client: Shared :class:`httpx.AsyncClient` (caller manages lifecycle).

    Returns:
        List of model dicts from the OR API response; empty on error.
    """
    try:
        resp = await client.get(_OR_FREE_MODELS_URL, timeout=10.0)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        log.warning("free_pool.or_fetch_failed err=%s", exc)
        return []

    # OR wraps results in {"data": [...]} or returns the list directly.
    if isinstance(data, dict):
        return data.get("data", [])
    if isinstance(data, list):
        return data
    return []


# ---------------------------------------------------------------------------
# Health probe
# ---------------------------------------------------------------------------


async def _probe_slug(
    client: httpx.AsyncClient,
    slug: str,
    or_api_key: str,
) -> tuple[bool, bool]:
    """Send a 1-token strict-JSON probe to ``slug``; return ``(healthy, byok_flip)``.

    Healthy = valid JSON response, no 4xx, within ``_PROBE_TIMEOUT`` s.

    MT-564: distinguish "BYOK-flipped at probe time" from a generic 4xx
    so the caller can drop the slug outright (instead of marking it
    cooldown-unhealthy and replaying it on the next sweep). The OR
    error envelope carries ``error.metadata.is_byok`` /
    ``provider_required_key`` when an upstream provider has flipped a
    free slug to BYOK between the catalog fetch and the probe.

    Args:
        client: Shared :class:`httpx.AsyncClient`.
        slug: OpenRouter model identifier.
        or_api_key: Bearer token for the OR master key.

    Returns:
        ``(healthy, byok_flip)`` — only one is ever ``True`` at a time.
    """
    payload = {
        "model": slug,
        "max_tokens": 1,
        "messages": [
            {"role": "system", "content": _PROBE_SYSTEM},
            {"role": "user", "content": _PROBE_USER},
        ],
    }
    try:
        resp = await client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {or_api_key}"},
            timeout=_PROBE_TIMEOUT,
        )
    except httpx.TimeoutException:
        log.debug("free_pool.probe_timeout slug=%s", slug)
        return False, False
    except Exception as exc:
        log.debug("free_pool.probe_error slug=%s err=%s", slug, exc)
        return False, False

    if resp.status_code >= 400:
        # MT-564: parse the OR error envelope for BYOK-flip markers so
        # the caller can drop the slug rather than re-trying it tomorrow.
        try:
            err = (resp.json() or {}).get("error", {}) or {}
            meta = err.get("metadata", {}) if isinstance(err, dict) else {}
            byok_flip = bool(
                meta.get("is_byok")
                or meta.get("provider_required_key")
                or "byok" in str(err.get("message", "")).lower(),
            )
        except Exception:
            byok_flip = False
        log.debug(
            "free_pool.probe_4xx slug=%s status=%d byok_flip=%s",
            slug,
            resp.status_code,
            byok_flip,
        )
        return False, byok_flip

    try:
        body = resp.json()
        content: str = (
            body.get("choices", [{}])[0].get("message", {}).get("content", "") or ""
        )
        json.loads(content.strip())
    except (json.JSONDecodeError, IndexError, KeyError, AttributeError):
        log.debug("free_pool.probe_invalid_json slug=%s", slug)
        return False, False

    return True, False


# ---------------------------------------------------------------------------
# Daily refresh job (called by APScheduler via scheduler.py)
# ---------------------------------------------------------------------------


async def refresh_free_pool(session: AsyncSession) -> int:
    """Refresh the free-pool cache from OR's top-weekly endpoint.

    Cron target: 04:00 UTC daily (registered in
    :func:`core.maintenance.scheduler._job_specs`).

    Steps:
      1. GET the OR top-weekly free model list.
      2. Filter out BYOK entries (``is_byok=true`` in the metadata).
      3. Probe the top ``_PROBE_LIMIT`` slugs with a 1-token strict-JSON call.
      4. Keep the first ``_POOL_SIZE`` that pass.
      5. Upsert the result into ``free_pool_cache``.
      6. Log entering/leaving slugs.

    Args:
        session: Active async SQLAlchemy session (advisory-lock context).

    Returns:
        Number of slugs written (0 if OR unreachable, row left unchanged).
    """
    settings = get_settings()
    # MT-82: ``Settings`` does not expose ``openrouter_api_key`` at the
    # top level; the OR key lives at ``settings.openrouter.api_key``.
    # ``getattr(..., "")`` swallowed the typo silently, so the cron has
    # been a no-op every day since MT-31 landed (free-pool cache stuck
    # on the hardcoded fallback triple, no dynamic refresh ever).
    or_api_key: str = (settings.openrouter.api_key or "").strip()

    if not or_api_key:
        log.warning("free_pool.refresh_skipped reason=no_or_api_key")
        return 0

    async with httpx.AsyncClient() as client:
        raw_models = await _fetch_or_top_free(client)
        if not raw_models:
            log.warning("free_pool.refresh_empty_catalog")
            return 0

        # Filter BYOK — the ``is_byok`` field guards the gemma-3-27b class
        # of failures where OR's credit pool empties and calls flip to BYOK.
        candidates = [
            m.get("id") or m.get("slug") or ""
            for m in raw_models
            if not m.get("is_byok", False)
        ]
        candidates = [s for s in candidates if s][:_PROBE_LIMIT]

        old_slugs, _ = await _read_cache(session)

        # MT-564: bound concurrent probes via a semaphore so a worst-case
        # 15-slug × 5 s timeout sweep finishes in ~25 s instead of 75 s.
        # ``return_exceptions=True`` keeps a single hung probe from
        # cancelling the rest.
        semaphore = asyncio.Semaphore(_PROBE_CONCURRENCY)
        byok_flipped: list[str] = []

        async def _bounded_probe(s: str) -> tuple[str, bool, bool]:
            async with semaphore:
                hp, byok = await _probe_slug(client, s, or_api_key)
            return s, hp, byok

        results = await asyncio.gather(
            *(_bounded_probe(s) for s in candidates),
            return_exceptions=True,
        )

        healthy: list[str] = []
        for entry in results:
            if isinstance(entry, BaseException):
                continue
            slug, ok, byok = entry
            log.debug(
                "free_pool.probe slug=%s ok=%s byok_flip=%s",
                slug,
                ok,
                byok,
            )
            if byok:
                byok_flipped.append(slug)
                continue
            if ok and len(healthy) < _POOL_SIZE:
                healthy.append(slug)

        if byok_flipped:
            log.warning(
                "free_pool.byok_flipped_slugs_dropped slugs=%s",
                byok_flipped,
            )

    if not healthy:
        # MT-89: when every probe fails, force the cache to the known-good
        # ``_FALLBACK_SLUGS`` triple instead of leaving stale-but-broken
        # slugs in place. The previous "early-return 0, keep last write"
        # path served BYOK-flipped slugs to every Free user for up to
        # 48 h while the resolver waited for the freshness window to
        # expire. Better a known fallback than known poison.
        log.warning(
            "free_pool.refresh_no_healthy_slugs reverting_to_fallback "
            "fallback=%s old=%s",
            _FALLBACK_SLUGS,
            old_slugs,
        )
        await _write_cache(session, list(_FALLBACK_SLUGS))
        return len(_FALLBACK_SLUGS)

    entered = set(healthy) - set(old_slugs)
    left = set(old_slugs) - set(healthy)
    if entered or left:
        log.info(
            "free_pool.pool_delta entered=%s left=%s new=%s",
            sorted(entered),
            sorted(left),
            healthy,
        )

    await _write_cache(session, healthy)
    return len(healthy)


__all__ = [
    "get_free_pool",
    "refresh_free_pool",
]
