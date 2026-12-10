"""The discovery agent's signal channels, described for a settings UI.

Listed apart from the job sources (:func:`core.sources.describe_sources`):
these are not job boards but the hints the discovery agent reads to find
employers. Each row: ``id``, ``display_name``, ``enabled``, ``needs_key`` and
the plain-text ``attribution`` a UI shows.

- ``hn_who_hiring`` and ``funding_rss`` are on unless the operator turns them
  off (``AGENT_SIGNALS_HN_WHO_HIRING`` / ``AGENT_SIGNALS_FUNDING_RSS``).
- ``web_search`` runs only on the user's own Tavily key (and not when the
  operator sets ``AGENT_TOOLS_TAVILY_ENABLED=false``).

This module reads settings only; it makes no network call.
"""

from __future__ import annotations

from typing import Any, Final

from core.agents.config import AgentSignals, AgentTools, user_tavily_key

_SIGNALS: Final[tuple[tuple[str, str, bool, str], ...]] = (
    (
        "hn_who_hiring",
        "Hacker News: Who is hiring?",
        False,
        'Company names from the monthly Hacker News "Who is hiring?" threads, read '
        "through the public HN search API. Each signal links to the original comment.",
    ),
    (
        "funding_rss",
        "Funding news",
        False,
        "Funding announcements from public news RSS feeds. Each signal names its "
        "publisher and links to the article.",
    ),
    (
        "web_search",
        "Web search (Tavily)",
        True,
        "Tavily web search on your own Tavily key. Search queries are sent to "
        "Tavily and may be used to train its models.",
    ),
)


def describe_signals(user_settings: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Signal channels with their current state for this user's settings."""
    signals = AgentSignals()
    out: list[dict[str, Any]] = []
    for signal_id, display_name, needs_key, attribution in _SIGNALS:
        if signal_id == "web_search":
            enabled = (
                bool(user_tavily_key(user_settings)) and AgentTools().tavily_enabled
            )
        else:
            enabled = bool(getattr(signals, signal_id, True))
        out.append(
            {
                "id": signal_id,
                "display_name": display_name,
                "enabled": enabled,
                "needs_key": needs_key,
                "attribution": attribution,
            }
        )
    return out


__all__ = ["describe_signals"]
