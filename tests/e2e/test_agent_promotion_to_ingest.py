"""End-to-end: ``promote_agent_postings_to_ingest`` after three ticks.

Run the agent for three ticks, then promote the buffered
``agent_job_postings`` rows into ``job_listings`` and assert the
inserted rows carry ``source LIKE 'agent_%'`` plus the original
``external_id`` so the dedup pointer is preserved across the bridge.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.agents.config import AgentBudgets, AgentConfig
from flows.agent_ingest import promote_agent_postings_to_ingest
from tests.e2e.conftest import E2EAgent

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


async def _truncate_listings(session: AsyncSession) -> None:
    """Wipe ``job_listings`` to keep this test hermetic across reruns."""
    await session.execute(
        text("DELETE FROM job_listings WHERE source LIKE 'agent_%'"),
    )
    await session.commit()


async def test_three_ticks_then_promote_into_job_listings(
    e2e_agent: E2EAgent,
    e2e_session: async_sessionmaker[AsyncSession],
) -> None:
    """Three ticks → promote → ``job_listings`` rows with ``source='agent_*'``.

    The coordinator's tick wrap already calls
    :func:`promote_agent_postings_to_ingest` (A-15 hop), so by the
    time the third tick returns the bridge has already drained every
    pending row. We re-arm the test by clearing ``promoted_ts`` and
    truncating ``job_listings`` so the explicit promote call below
    rebuilds a hermetic snapshot to assert against.
    """
    async with e2e_session() as s:
        await _truncate_listings(s)

    await e2e_agent.boot()
    for _ in range(3):
        await e2e_agent.run_one_tick()

    cfg = AgentConfig(
        enabled=True,
        budgets=AgentBudgets(),
    )
    async with e2e_session() as s:
        # Re-arm the bridge: drop any rows the auto-promote landed,
        # clear the stamp, then call the bridge directly so the
        # ``inserted`` count reflects this scenario alone.
        await _truncate_listings(s)
        await s.execute(
            text(
                "UPDATE agent_job_postings SET promoted_ts = NULL "
                " WHERE source_channel LIKE 'ats_%' "
                "    OR source_channel = 'schema_org' "
                "    OR source_channel = 'html_heuristic' "
                "    OR source_channel = 'html_llm_extract'",
            ),
        )
        await s.commit()

        report = await promote_agent_postings_to_ingest(s, config=cfg)
        await s.commit()

        listings = await s.execute(
            text(
                "SELECT source, external_id, role_title, work_type "
                "  FROM job_listings WHERE source LIKE 'agent_%' "
                " ORDER BY source, external_id",
            ),
        )
        rows = listings.mappings().all()

    assert report.inserted >= 1, report
    assert len(rows) >= 1
    sources = {row["source"] for row in rows}
    # At least one canonical channel is preserved through the bridge.
    assert any(s.startswith("agent_ats_greenhouse") for s in sources), sources

    # external_id round-trips so the dedup pointer survives the
    # promotion (the bridge's INSERT keys on (source, external_id)).
    external_ids = {row["external_id"] for row in rows}
    assert "1001" in external_ids or "1002" in external_ids, external_ids

    # Cleanup — keep the suite hermetic across reruns.
    async with e2e_session() as s:
        await _truncate_listings(s)
