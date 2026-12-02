"""MT-543 regression: a single failing source must not abort the wave.

The supervisor used to call ``ingest_jobs`` with one source. When that
source raised in ``initialize()``, the entire cycle ended with zero
saves even though Greenhouse / RemoteOK were healthy. The new
``ingest_wave`` orchestrator isolates per-source exceptions and
aggregates a single report.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from flows.ingest_wave import ingest_wave


@pytest.mark.asyncio
async def test_one_source_raise_does_not_block_others() -> None:
    """LinkedIn raises; Greenhouse + RemoteOK still produce rows."""

    async def _stub(query, location, source, limit, user_id, **_kw):
        if source == "linkedin":
            raise RuntimeError("LinkedIn adapter enabled but creds are empty.")
        return {
            "saved": 7 if source == "greenhouse" else 3,
            "filtered": 0,
            "failed": 0,
            "total_fetched": 10,
        }

    with (
        patch(
            "flows.ingest_wave.get_enabled_names",
            return_value=["linkedin", "greenhouse", "remoteok"],
        ),
        patch("flows.ingest_wave.ingest_jobs", new=AsyncMock(side_effect=_stub)),
    ):
        report = await ingest_wave(
            query="python",
            location="Remote",
            user_id="00000000-0000-0000-0000-000000000001",
        )

    assert report["saved"] == 10  # 7 + 3, LinkedIn isolated
    assert report["sources_failed"] == 1
    assert report["per_source"]["linkedin"]["failed"] == 1
    assert report["per_source"]["greenhouse"]["saved"] == 7
    assert report["per_source"]["remoteok"]["saved"] == 3


@pytest.mark.asyncio
async def test_empty_enabled_set_returns_empty_report() -> None:
    """No enabled sources → fast no-op, never raises."""
    with patch("flows.ingest_wave.get_enabled_names", return_value=[]):
        report = await ingest_wave(query="python", user_id=None)
    assert report["saved"] == 0
    assert report["sources_failed"] == 0
    assert report["per_source"] == {}


@pytest.mark.asyncio
async def test_source_init_failed_stat_propagates() -> None:
    """``source_init_failed`` from ingest_jobs counts toward sources_failed."""

    async def _stub(query, location, source, limit, user_id, **_kw):
        if source == "linkedin":
            return {
                "saved": 0,
                "filtered": 0,
                "failed": 0,
                "source_init_failed": 1,
            }
        return {"saved": 5, "filtered": 0, "failed": 0}

    with (
        patch(
            "flows.ingest_wave.get_enabled_names",
            return_value=["linkedin", "greenhouse"],
        ),
        patch("flows.ingest_wave.ingest_jobs", new=AsyncMock(side_effect=_stub)),
    ):
        report = await ingest_wave(query="python", user_id="u1")

    assert report["sources_failed"] == 1
    assert report["source_init_failed"] == 1
    assert report["saved"] == 5
