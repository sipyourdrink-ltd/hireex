"""Two new Tavily call sites (T-507 step D) — gated, additive, additive.

* :func:`boot_decomposition_fresh_news` — when a signal channel is
  unfamiliar for a company (no probe row for that company within
  ``_FRESH_NEWS_LOOKBACK_DAYS``), fetch three recent Tavily news
  snippets so the decomposition LLM has context. Default OFF
  (:attr:`AgentTools.tavily_boot_decomp`).

* :func:`fire_query_augment_seed` — for seed queries with historical
  ``yield_count < 2``, add one Tavily result set alongside the primary
  channel. Default OFF
  (:attr:`AgentTools.tavily_fire_query_augment`).

Both sites honour:

* the per-tick :class:`TickTavilyBudget` ceiling,
* the feature flag,
* the Tavily key resolver,
* rate-limit errors (swallowed with
  :attr:`TavilySkipReason.RATE_LIMIT`).

Failures never re-raise — every call site returns ``None`` / ``[]`` so
the agent stays on its existing code path when Tavily is unavailable or
disabled.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text as sa_text
import structlog

from core.agents.adapters.tavily import TavilyRateLimit, TavilyUnavailable
from core.agents.config import TavilySkipReason
from core.agents.tavily_gate import emit_called, emit_skipped

if TYPE_CHECKING:
    from collections.abc import Callable

    from core.agents.adapters.web_search import WebSearchResult
    from core.agents.audit_log import AuditLog
    from core.agents.config import AgentConfig
    from core.agents.tavily_gate import TickTavilyBudget


log = structlog.get_logger(__name__)

# 14 d lookback for the fresh-news probe — blueprint §C in T-507 ticket.
_FRESH_NEWS_LOOKBACK_DAYS: int = 14
# How many news snippets to fetch on the fresh-news probe. Three is
# enough context for the decomposition LLM to flag fresh hiring signals
# without inflating token counts.
_FRESH_NEWS_LIMIT: int = 3
# yield_count threshold below which a seed query is considered
# under-performing and worth augmenting. Matches the ticket spec.
_YIELD_AUGMENT_THRESHOLD: int = 2


async def boot_decomposition_fresh_news(
    *,
    company_domain: str,
    config: AgentConfig,
    budget: TickTavilyBudget | None,
    audit: AuditLog | None = None,
    session_factory: Callable[[], Any] | None = None,
    user_id: str | None = None,
) -> list[WebSearchResult]:
    """Fetch up to 3 recent news snippets for a company; gated end-to-end.

    Gate order:

    1. Feature flag (:attr:`AgentTools.tavily_boot_decomp`).
    2. The user's own Tavily key (:meth:`AgentTools.tavily_key_for_user`).
    3. Fresh-news lookback — if a boot-decomp probe fired within the
       last 14 d for this domain, skip as ``cache_hit``.
    4. Per-tick cap (:class:`TickTavilyBudget`).

    Args:
        company_domain: Lowercase domain string (the dedup primary key).
        config: :class:`AgentConfig` — for the feature flag + key.
        budget: :class:`TickTavilyBudget` — the per-tick call ceiling.
            Pass ``None`` to skip the budget gate (test path).
        audit: Optional HMAC audit writer.
        session_factory: Optional callable returning a fresh
            :class:`AsyncSession` for the 14 d lookback query. Pass
            ``None`` to skip the lookback (test / deterministic path).

    Returns:
        Up to :data:`_FRESH_NEWS_LIMIT` :class:`WebSearchResult` rows.
        Empty list on any gate / adapter failure.
    """
    if not config.tools.tavily_boot_decomp:
        await emit_skipped(
            audit,
            reason=TavilySkipReason.FEATURE_FLAG_OFF,
            site="boot_decomp",
            extra={"company_domain": company_domain},
        )
        return []

    key = config.tools.tavily_key_for_user(user_id)
    if not key:
        await emit_skipped(
            audit,
            reason=TavilySkipReason.NO_KEY,
            site="boot_decomp",
            extra={"company_domain": company_domain},
        )
        return []

    if session_factory is not None and await _recent_probe_exists(
        session_factory=session_factory,
        company_domain=company_domain,
    ):
        await emit_skipped(
            audit,
            reason=TavilySkipReason.CACHE_HIT,
            site="boot_decomp",
            extra={"company_domain": company_domain},
        )
        return []

    if budget is not None and not budget.try_consume():
        await emit_skipped(
            audit,
            reason=TavilySkipReason.BUDGET_EXHAUSTED,
            site="boot_decomp",
            extra={"company_domain": company_domain},
        )
        return []

    # MT-254: cross-tick global Tavily wallet (Redis). Sits above the
    # per-tick budget to cap ops-wide daily spend at saturation.
    from core.agents.tavily_wallet import tavily_wallet

    decision = await tavily_wallet.try_consume(user_id=user_id)
    if not decision.allowed:
        reason = (
            TavilySkipReason.GLOBAL_BUDGET_EXHAUSTED
            if decision.reason == "global_budget_exhausted"
            else TavilySkipReason.USER_BUDGET_EXHAUSTED
        )
        await emit_skipped(
            audit,
            reason=reason,
            site="boot_decomp",
            extra={
                "company_domain": company_domain,
                "user_id": user_id or "<none>",
            },
        )
        return []

    await emit_called(
        audit,
        site="boot_decomp",
        extra={"company_domain": company_domain},
    )
    return await _run_tavily_search(
        key=key,
        query=f"{company_domain} hiring news",
        limit=_FRESH_NEWS_LIMIT,
        site="boot_decomp",
        audit=audit,
    )


async def fire_query_augment_seed(
    *,
    query_text: str,
    query_yield_count: int,
    config: AgentConfig,
    budget: TickTavilyBudget | None,
    audit: AuditLog | None = None,
    user_id: str | None = None,
) -> list[WebSearchResult]:
    """Augment a seed query whose historical ``yield_count`` is low.

    Args:
        query_text: The seed-query string to fan out against Tavily.
        query_yield_count: Historical yield for this query (from
            ``agent_queries.yield_count``).
        config: :class:`AgentConfig` — for the feature flag + key.
        budget: :class:`TickTavilyBudget` — per-tick cap. ``None``
            skips the budget gate (test path).
        audit: Optional HMAC audit writer.

    Returns:
        Up to 5 :class:`WebSearchResult` rows. Empty list on any gate or
        adapter failure.
    """
    if not config.tools.tavily_fire_query_augment:
        await emit_skipped(
            audit,
            reason=TavilySkipReason.FEATURE_FLAG_OFF,
            site="fire_query_augment",
            extra={"query": query_text[:120]},
        )
        return []

    if query_yield_count >= _YIELD_AUGMENT_THRESHOLD:
        # The query is already producing — no augment needed.
        await emit_skipped(
            audit,
            reason=TavilySkipReason.FEATURE_FLAG_OFF,
            site="fire_query_augment",
            extra={
                "query": query_text[:120],
                "hint": "yield_above_threshold",
                "yield_count": query_yield_count,
            },
        )
        return []

    key = config.tools.tavily_key_for_user(user_id)
    if not key:
        await emit_skipped(
            audit,
            reason=TavilySkipReason.NO_KEY,
            site="fire_query_augment",
            extra={"query": query_text[:120]},
        )
        return []

    if budget is not None and not budget.try_consume():
        await emit_skipped(
            audit,
            reason=TavilySkipReason.BUDGET_EXHAUSTED,
            site="fire_query_augment",
            extra={"query": query_text[:120]},
        )
        return []

    # MT-254: cross-tick global Tavily wallet — gates ops-wide spend.
    from core.agents.tavily_wallet import tavily_wallet

    decision = await tavily_wallet.try_consume(user_id=user_id)
    if not decision.allowed:
        reason = (
            TavilySkipReason.GLOBAL_BUDGET_EXHAUSTED
            if decision.reason == "global_budget_exhausted"
            else TavilySkipReason.USER_BUDGET_EXHAUSTED
        )
        await emit_skipped(
            audit,
            reason=reason,
            site="fire_query_augment",
            extra={
                "query": query_text[:120],
                "user_id": user_id or "<none>",
            },
        )
        return []

    await emit_called(
        audit,
        site="fire_query_augment",
        extra={"query": query_text[:120]},
    )
    return await _run_tavily_search(
        key=key,
        query=query_text,
        limit=5,
        site="fire_query_augment",
        audit=audit,
        user_id=user_id,
    )


# --------------------------------------------------------------------------- #
# Helpers.
# --------------------------------------------------------------------------- #


async def _run_tavily_search(
    *,
    key: str,
    query: str,
    limit: int,
    site: str,
    audit: AuditLog | None,
    user_id: str | None = None,
) -> list[WebSearchResult]:
    """Construct a fresh :class:`TavilyWebSearch`, run ``query``, swallow errors.

    Routes every failure through :func:`emit_skipped` with the matching
    :class:`TavilySkipReason` so the audit log explains the skip. Returns
    an empty list on every error path.

    MT-593: ``user_id`` (when known) flows into the adapter so the
    per-domain ratelimit bucket is namespaced per tenant.
    """
    # Lazy import keeps the module load graph minimal and matches the
    # registry resolver's own deferred import (transient deps like
    # httpx + respx live under the Tavily adapter, not this module).
    from core.agents.adapters.tavily import TavilyWebSearch

    try:
        tool = TavilyWebSearch(api_key=key, user_id=user_id)
    except TavilyUnavailable:
        await emit_skipped(
            audit,
            reason=TavilySkipReason.NO_KEY,
            site=site,
        )
        return []
    try:
        results = await tool.search(query, max_results=limit)
    except TavilyRateLimit:
        await emit_skipped(
            audit,
            reason=TavilySkipReason.RATE_LIMIT,
            site=site,
        )
        return []
    except Exception as exc:
        log.warning(
            "agent.tavily_augment.search_failed",
            site=site,
            error=str(exc),
        )
        await emit_skipped(
            audit,
            reason=TavilySkipReason.RATE_LIMIT,
            site=site,
            extra={"error": type(exc).__name__},
        )
        return []
    return results or []


async def _recent_probe_exists(
    *,
    session_factory: Callable[[], Any],
    company_domain: str,
) -> bool:
    """Return ``True`` if a Tavily-sourced probe fired within 14 d.

    Reads ``agent_probes`` for rows with ``kind='boot_decomposition'``
    whose ``input_hash`` contains ``company_domain`` (best-effort
    deterministic signal). Any DB failure returns ``False`` so a
    degraded DB never keeps Tavily from firing forever; the audit row
    downstream will record ``CACHE_HIT`` or the genuine skip reason.
    """
    cutoff = datetime.now(tz=UTC) - timedelta(days=_FRESH_NEWS_LOOKBACK_DAYS)
    try:
        async with session_factory() as session:
            row = await session.execute(
                sa_text(
                    "SELECT 1 FROM agent_probes "
                    "WHERE kind = 'boot_decomposition' "
                    "  AND ts > :cutoff "
                    "  AND (output::text ILIKE :pat) "
                    "LIMIT 1",
                ),
                {"cutoff": cutoff, "pat": f"%{company_domain}%"},
            )
            return row.first() is not None
    except Exception as exc:
        log.debug(
            "agent.tavily_augment.probe_lookup_failed",
            company_domain=company_domain,
            error=str(exc),
        )
        return False


__all__ = (
    "boot_decomposition_fresh_news",
    "fire_query_augment_seed",
)
