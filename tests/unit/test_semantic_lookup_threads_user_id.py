"""MT-553 regression: ``semantic_lookup`` must forward ``user_id`` to
``fetch_scored_axes``. The anti-cross-tenant guard in MT-252 returns
``{}`` when ``user_id`` is missing, which silently broke every
ingest-time near-duplicate path.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from core.semantic import dedup as dedup_mod


@pytest.mark.asyncio
async def test_semantic_lookup_forwards_user_id_to_fetch_axes() -> None:
    raw = {
        "role_title": "Senior AI Engineer",
        "company_title": "Anthropic",
        "role_location": "Remote",
        "role_description": "Build great things with LLMs. " * 30,
    }
    expected_user_id = "00000000-0000-0000-0000-000000000abc"

    mock_embedder = AsyncMock()
    mock_embedder.embed = AsyncMock(return_value=[0.1] * 768)
    mock_embedder.model_name = "stub-embedder"

    with (
        patch.object(dedup_mod, "is_enabled", return_value=True),
        patch.object(dedup_mod, "_resolve_threshold", return_value=0.95),
        patch.object(
            dedup_mod,
            "nearest_neighbor",
            new=AsyncMock(return_value=(123, 0.99)),
        ),
        patch.object(
            dedup_mod,
            "fetch_scored_axes",
            new=AsyncMock(return_value={"unified_score": 87}),
        ) as mock_fetch,
    ):
        result = await dedup_mod.semantic_lookup(
            raw,
            embedder=mock_embedder,
            user_id=expected_user_id,
        )

    assert result is not None
    assert result.source_job_id == 123
    assert result.scored_axes == {"unified_score": 87}
    # The bug: this used to be called positionally with no user_id kwarg.
    mock_fetch.assert_awaited_once_with(123, user_id=expected_user_id)


@pytest.mark.asyncio
async def test_semantic_lookup_returns_none_when_axes_empty() -> None:
    """No score row → no reuse — we must NOT skip the LLM."""
    raw = {
        "role_title": "Senior AI Engineer",
        "company_title": "Anthropic",
        "role_location": "Remote",
        "role_description": "Build great things with LLMs. " * 30,
    }
    mock_embedder = AsyncMock()
    mock_embedder.embed = AsyncMock(return_value=[0.1] * 768)
    mock_embedder.model_name = "stub-embedder"

    with (
        patch.object(dedup_mod, "is_enabled", return_value=True),
        patch.object(dedup_mod, "_resolve_threshold", return_value=0.95),
        patch.object(
            dedup_mod,
            "nearest_neighbor",
            new=AsyncMock(return_value=(123, 0.99)),
        ),
        patch.object(
            dedup_mod,
            "fetch_scored_axes",
            new=AsyncMock(return_value={}),
        ),
    ):
        result = await dedup_mod.semantic_lookup(
            raw,
            embedder=mock_embedder,
            user_id="u1",
        )
    assert result is None
