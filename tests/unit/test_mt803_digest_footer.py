"""MT-803 — daily-digest "we're alive" footer (Plus / Pro only)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.notifications.digest_email import (
    DigestFooterStats,
    build_footer_stats,
    is_eligible,
    render_html_footer,
    render_text_footer,
)


def test_is_eligible_only_paid_tiers() -> None:
    """Free / None / unknown plans never receive the footer."""
    assert is_eligible("plus") is True
    assert is_eligible("pro") is True
    assert is_eligible("PLUS") is True
    assert is_eligible("free") is False
    assert is_eligible(None) is False
    assert is_eligible("") is False
    assert is_eligible("standard") is False


def test_render_text_footer_silent_on_zero_stats() -> None:
    """All-zero stats render to empty so the email body stays clean."""
    stats = DigestFooterStats(ingested_jobs=0, sources_count=0, shipped=0)
    assert render_text_footer(stats, plan="pro") == ""
    assert render_html_footer(stats, plan="pro") == ""


def test_render_text_footer_skip_for_free_users() -> None:
    """Even with non-zero stats free users see no footer."""
    stats = DigestFooterStats(ingested_jobs=42, sources_count=3, shipped=5)
    assert render_text_footer(stats, plan="free") == ""
    assert render_html_footer(stats, plan="free") == ""


def test_render_text_footer_canonical_copy() -> None:
    """The text footer is the canonical 'yesterday we ingested X' line."""
    stats = DigestFooterStats(ingested_jobs=142, sources_count=4, shipped=5)
    out = render_text_footer(stats, plan="plus")
    assert "ingested 142 jobs" in out
    assert "from 4 sources" in out
    assert "shipped you 5" in out
    # Two leading newlines so the footer separates from the body.
    assert out.startswith("\n\n")


def test_render_text_footer_singular_source_grammar() -> None:
    """One source → singular 'source' (no '1 sources' grammar fail)."""
    stats = DigestFooterStats(ingested_jobs=10, sources_count=1, shipped=2)
    out = render_text_footer(stats, plan="pro")
    assert "from 1 source " in out
    assert "from 1 sources" not in out


def test_render_html_footer_inline_styles() -> None:
    """HTML footer carries inline styles so SpamAssassin sees real markup."""
    stats = DigestFooterStats(ingested_jobs=10, sources_count=2, shipped=1)
    out = render_html_footer(stats, plan="plus")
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
