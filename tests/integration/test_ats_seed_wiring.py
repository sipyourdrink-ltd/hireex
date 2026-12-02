"""MT-541 regression: ATS-direct adapters must honour the
``companies_seed`` table on installs without ``config/ats_companies.toml``.

We mock the DB layer + TOML loader so the test runs without Postgres,
and assert ``GreenhouseAdapter._slugs`` is populated from the seed.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from core.sources.ats_direct.adapter import GreenhouseAdapter
from core.sources.ats_direct.companies import load_companies_with_seed


@pytest.mark.asyncio
async def test_seed_populates_slugs_when_toml_missing() -> None:
    with (
        patch(
            "core.sources.ats_direct.companies.load_companies",
            return_value=[],
        ),
        patch(
            "core.sources.ats_direct.companies.load_companies_db_seed",
            new=AsyncMock(return_value=["anthropic", "openai", "stripe"]),
        ),
    ):
        slugs = await load_companies_with_seed("greenhouse")
    assert slugs == ["anthropic", "openai", "stripe"]


@pytest.mark.asyncio
async def test_toml_wins_on_collision_then_seed_appends() -> None:
    """TOML override is preserved verbatim; seed appends new slugs only."""
    with (
        patch(
            "core.sources.ats_direct.companies.load_companies",
            return_value=["anthropic"],
        ),
        patch(
            "core.sources.ats_direct.companies.load_companies_db_seed",
            new=AsyncMock(return_value=["anthropic", "openai"]),
        ),
    ):
        slugs = await load_companies_with_seed("greenhouse")
    assert slugs == ["anthropic", "openai"]


@pytest.mark.asyncio
async def test_greenhouse_adapter_uses_merged_slug_list() -> None:
    """``GreenhouseAdapter.initialize`` reflects the merged seed list."""
    with patch(
        "core.sources.ats_direct.adapter.load_companies_with_seed",
        new=AsyncMock(return_value=["anthropic", "openai"]),
    ):
        adapter = GreenhouseAdapter()
        await adapter.initialize()
        try:
            assert adapter._slugs == ["anthropic", "openai"]
        finally:
            await adapter.teardown()
