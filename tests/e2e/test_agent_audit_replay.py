"""End-to-end: replay ``agent_audit_entries`` produces a bit-identical graph.

§11 invariant. Run three ticks, snapshot every ``agent_*`` table,
truncate the graph, replay the audit log into the empty DB, snapshot
again, and assert the two snapshots match modulo volatile metadata
(timestamps, embeddings, surrogate ``id`` columns).
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.e2e.conftest import E2EAgent, replay_from_audit

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


async def _dump_postings(
    session: AsyncSession,
) -> list[tuple[str, str, str, str, str | None]]:
    """Return the canonical posting projection used for diffing."""
    rows = await session.execute(
        text(
            "SELECT source_channel, external_id, role_title, status, "
            "       role_location "
            "  FROM agent_job_postings "
            " ORDER BY source_channel, external_id",
        ),
    )
    return [
        (
            row.source_channel,
            row.external_id,
            row.role_title,
            row.status,
            row.role_location,
        )
        for row in rows.all()
    ]


async def _dump_companies(
    session: AsyncSession,
) -> list[tuple[str, str]]:
    """Return ``(domain, name_canonical)`` for diffing."""
    rows = await session.execute(
        text(
            "SELECT domain, name_canonical FROM agent_companies  ORDER BY domain",
        ),
    )
    return [(row.domain, row.name_canonical) for row in rows.all()]


async def _dump_signals(
    session: AsyncSession,
) -> list[tuple[str, str, str | None]]:
    """Return ``(source_channel, raw_text, url)`` for diffing."""
    rows = await session.execute(
        text(
            "SELECT source_channel, raw_text, url FROM agent_signals "
            " ORDER BY source_channel, raw_text",
        ),
    )
    return [(row.source_channel, row.raw_text, row.url) for row in rows.all()]


async def _dump_probes(
    session: AsyncSession,
) -> list[tuple[str, str]]:
    """Return ``(kind, input_hash)`` for diffing."""
    rows = await session.execute(
        text(
            "SELECT kind, input_hash FROM agent_probes  ORDER BY kind, input_hash",
        ),
    )
    return [(row.kind, row.input_hash) for row in rows.all()]


async def _snapshot_graph(session: AsyncSession) -> dict[str, Any]:
    """Bundle every ``agent_*`` projection into one dict."""
    return {
        "companies": await _dump_companies(session),
        "signals": await _dump_signals(session),
        "postings": await _dump_postings(session),
        "probes": await _dump_probes(session),
    }


async def _read_audit_chain(session: AsyncSession) -> list[dict[str, Any]]:
    """Read the full ``agent_audit_entries`` chain in id-ascending order."""
    rows = await session.execute(
        text(
            "SELECT id, event, ref_ids FROM agent_audit_entries  ORDER BY id ASC",
        ),
    )
    return [
        {
            "id": int(row["id"]),
            "event": row["event"],
            "ref_ids": dict(row.get("ref_ids") or {}),
        }
        for row in rows.mappings().all()
    ]


async def _truncate_graph(session: AsyncSession) -> None:
    """Wipe every ``agent_*`` non-audit table and the audit chain itself."""
    # Truncating the audit chain is allowed because the replay rebuilds
    # only the graph; the chain is the source-of-truth, not the target.
    await session.execute(
        text(
            "TRUNCATE TABLE agent_job_postings, agent_companies, "
            "               agent_signals, agent_probes "
            " RESTART IDENTITY CASCADE",
        ),
    )
    await session.commit()


async def test_audit_replay_produces_identical_graph(
    e2e_agent: E2EAgent,
    e2e_session: async_sessionmaker[AsyncSession],
) -> None:
    """Snapshot → wipe → replay → snapshot → diff."""
    await e2e_agent.boot()
    for _ in range(3):
        await e2e_agent.run_one_tick()

    async with e2e_session() as s:
        snapshot_before = await _snapshot_graph(s)
        audit_rows = await _read_audit_chain(s)
        await _truncate_graph(s)
        empty = await _snapshot_graph(s)
        # Sanity — the truncate actually emptied the graph.
        assert empty["companies"] == []
        assert empty["postings"] == []
        await replay_from_audit(s, audit_rows)
        snapshot_after = await _snapshot_graph(s)

    # Bit-identical comparison on the canonical projection (no
    # auto-incrementing ids, no timestamps, no embeddings).
    assert snapshot_after["companies"] == snapshot_before["companies"]
    assert snapshot_after["signals"] == snapshot_before["signals"]
    assert snapshot_after["postings"] == snapshot_before["postings"]
    assert snapshot_after["probes"] == snapshot_before["probes"]
