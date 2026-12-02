"""Web-search tool protocol + gated registry resolver (A-13).

One tiny Protocol (`WebSearchTool`) plus a DTO (`WebSearchResult`) and a
single resolver (`get_enabled_web_search`). The scheduler's
``fire_query(channel="web")`` calls the resolver per tick; when Tavily
is off or its key is missing the resolver returns ``None`` and the
scheduler degrades to the other channels without crashing the tick.

Three ``SupportsX`` capability protocols sit alongside the core
``WebSearchTool``: ``SupportsExtract``, ``SupportsCrawl``,
``SupportsMap``. They describe the Tavily adapter's optional ``/extract
/crawl /map`` endpoints without forcing every future ``WebSearchTool``
implementation to satisfy them. Callers ``isinstance``-check for the
capability they need and only invoke the method when the check passes.

ADR-003: Protocol over ABC — the surface is small, a single v1
implementation is planned (Tavily), and the leaves do not share
behaviour worth inheriting.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, Protocol, runtime_checkable

from pydantic import BaseModel

if TYPE_CHECKING:
    from core.agents.config import AgentConfig


class WebSearchResult(BaseModel):
    """Parsed Tavily-shaped result row (title / url / snippet / score)."""

    title: str
    url: str
    snippet: str
    score: float


@runtime_checkable
class WebSearchTool(Protocol):
    """Generic web-search tool surface (§13)."""

    name: ClassVar[str]
    enabled: ClassVar[bool]

    async def search(
        self,
        query: str,
        *,
        max_results: int = 10,
    ) -> list[WebSearchResult]:
        """Run ``query`` and return ranked results. Impl per-tool."""
        ...


@runtime_checkable
class SupportsExtract(Protocol):
    """Capability: single-URL content extraction → markdown / raw text."""

    async def extract(
        self,
        url: str,
        *,
        extract_depth: str = "advanced",
        fmt: str = "markdown",
    ) -> dict[str, Any] | None:
        """Extract clean content from ``url`` or return ``None``."""
        ...


@runtime_checkable
class SupportsCrawl(Protocol):
    """Capability: bounded recursive crawl from a root URL."""

    async def crawl(
        self,
        url: str,
        *,
        max_depth: int = 2,
        max_breadth: int = 20,
        limit: int = 50,
        extract_depth: str = "basic",
    ) -> list[dict[str, Any]]:
        """Recursively crawl ``url`` and return per-page dicts."""
        ...


@runtime_checkable
class SupportsMap(Protocol):
    """Capability: sitemap-like flat URL enumeration on a domain."""

    async def map(
        self,
        url: str,
        *,
        max_depth: int = 2,
        max_breadth: int = 40,
        limit: int = 100,
    ) -> list[str]:
        """Return a flat URL list for ``url``'s domain."""
        ...


def get_enabled_web_search(
    config: AgentConfig,
    *,
    user_id: str | None = None,
) -> WebSearchTool | None:
    """Return the first enabled :class:`WebSearchTool`, or ``None``.

    Key resolution delegates to :attr:`AgentTools.resolved_tavily_key`
    which walks user_settings → env → pydantic default in that order, so
    the /settings UI override wins over .env without a restart. Returns
    ``None`` when the toggle is explicitly off or no key is available —
    the scheduler treats that as "tool unavailable" and degrades to the
    other channels without crashing the tick.

    MT-593: ``user_id`` (when supplied) namespaces the per-domain
    ratelimit bucket so one tenant's burst on ``api.tavily.com`` cannot
    starve another tenant's coordinator on the same upstream.
    """
    if not config.tools.tavily_enabled:
        return None
    key = config.tools.resolved_tavily_key
    if not key:
        return None
    # Lazy import so callers that never enable Tavily never pay the
    # module-import cost, and so a broken ``tavily.py`` (e.g. missing
    # transitive dep in a degraded env) cannot take the registry down at
    # import time.
    from core.agents.adapters.tavily import (
        TavilyUnavailable,
        TavilyWebSearch,
    )

    try:
        return TavilyWebSearch(api_key=key, user_id=user_id)
    except TavilyUnavailable:
        return None


__all__ = (
    "SupportsCrawl",
    "SupportsExtract",
    "SupportsMap",
    "WebSearchResult",
    "WebSearchTool",
    "get_enabled_web_search",
)
