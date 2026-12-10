"""MT-803 — daily-digest "we're alive" footer, rendered for every user."""

from __future__ import annotations

from datetime import UTC, datetime
import inspect
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.notifications import digest_email
from core.notifications.digest_email import (
    DigestFooterStats,
    build_footer_stats,
    render_html_footer,
    render_text_footer,
)


def test_footer_renderers_take_stats_only() -> None:
    """The footer has no per-user eligibility input."""
    assert list(inspect.signature(render_text_footer).parameters) == ["stats"]
    assert list(inspect.signature(render_html_footer).parameters) == ["stats"]
    assert not hasattr(digest_email, "is_eligible")


def test_render_text_footer_silent_on_zero_stats() -> None:
    """All-zero stats render to empty so the email body stays clean."""
    stats = DigestFooterStats(ingested_jobs=0, sources_count=0, shipped=0)
    assert render_text_footer(stats) == ""
    assert render_html_footer(stats) == ""


def test_render_text_footer_canonical_copy() -> None:
    """The text footer is the canonical 'yesterday we ingested X' line."""
    stats = DigestFooterStats(ingested_jobs=142, sources_count=4, shipped=5)
    out = render_text_footer(stats)
    assert "ingested 142 jobs" in out
    assert "from 4 sources" in out
    assert "shipped you 5" in out
    # Two leading newlines so the footer separates from the body.
    assert out.startswith("\n\n")


def test_render_text_footer_singular_source_grammar() -> None:
    """One source → singular 'source' (no '1 sources' grammar fail)."""
    stats = DigestFooterStats(ingested_jobs=10, sources_count=1, shipped=2)
    out = render_text_footer(stats)
    assert "from 1 source " in out
    assert "from 1 sources" not in out


def test_render_html_footer_inline_styles() -> None:
    """HTML footer carries inline styles so SpamAssassin sees real markup."""
    stats = DigestFooterStats(ingested_jobs=10, sources_count=2, shipped=1)
    out = render_html_footer(stats)
    assert "<p" in out
    assert "style=" in out
    assert "ingested 10 jobs" in out


@pytest.mark.asyncio
async def test_build_footer_stats_returns_zeroes_on_db_error() -> None:
    """A DB blip degrades to zeroed stats — caller renders empty footer."""
    session = MagicMock()
    session.execute = AsyncMock(side_effect=RuntimeError("schema missing"))

    stats = await build_footer_stats(session, user_id="abc")
    assert stats.ingested_jobs == 0
    assert stats.sources_count == 0
    assert stats.shipped == 0


@pytest.mark.asyncio
async def test_build_footer_stats_aggregates_yesterday_window() -> None:
    """Happy path — global + per-user counts feed the dataclass."""

    def _global_row() -> Any:
        m = MagicMock()
        m.mappings.return_value.first.return_value = {"jobs": 142, "sources": 4}
        return m

    def _user_row() -> Any:
        m = MagicMock()
        m.scalar.return_value = 5
        return m

    queue = [_global_row(), _user_row()]

    async def _execute(stmt: Any, params: Any = None) -> Any:
        return queue.pop(0)

    session = MagicMock()
    session.execute = AsyncMock(side_effect=_execute)
    now = datetime(2026, 4, 30, 7, 30, tzinfo=UTC)
    stats = await build_footer_stats(session, user_id="abc", now=now)
    assert stats.ingested_jobs == 142
    assert stats.sources_count == 4
    assert stats.shipped == 5
