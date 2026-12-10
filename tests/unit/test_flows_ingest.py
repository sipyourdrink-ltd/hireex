"""T-311 unit tests for the ingest flow's provenance path.

We patch the DB session boundary and the save helpers so no real Postgres
round-trip happens. The assertions focus on behaviour:

1. ``generate_job_id`` is invoked for every listing so the dedup_hash is
   materialized before save.
2. ``bulk_save_job_listings`` propagates ``search_query`` and
   ``search_location`` down to the provenance stamp.
3. ``_stamp_provenance`` runs the right SQL with ``first_seen``/``last_seen``
   bind params.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.db.models import JobListing
from core.utils.dedup import generate_job_id
from flows import ingest as ingest_module
from flows.ingest import (
    _stamp_provenance,
    bulk_save_job_listings,
)


@pytest.fixture(autouse=True)
def _silence_prefect_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace Prefect's get_run_logger with a stdlib logger for these tests."""
    import logging as _logging

    monkeypatch.setattr(
        ingest_module, "get_run_logger", lambda: _logging.getLogger("t")
    )


def _make_listing(eid: str = "abc") -> JobListing:
    return JobListing(
        source="greenhouse",
        external_id=eid,
        role_title="Staff AI Engineer",
        company_title="Example Inc",
        role_location="Remote",
        role_description="We build AI agents and orchestrate them at scale.",
        job_posting_url="https://example.com/job/1",
        collection_date=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_bulk_save_computes_dedup_hash_and_stamps_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """bulk_save_job_listings computes per-row dedup_hash and calls the stamp helper."""
    listings = [_make_listing("a"), _make_listing("b")]
    expected_hashes = {
        j.external_id: generate_job_id(j.role_title, j.company_title, j.role_location)
        for j in listings
    }

    # Fake async session: records execute() calls, no-ops commit/flush.
    session = MagicMock()
    session.execute = AsyncMock()
    session.commit = AsyncMock()
    session.flush = AsyncMock()
    session.add_all = MagicMock()

    # Context manager that yields our fake session.
    class _SessionCtx:
        async def __aenter__(self) -> Any:
            return session

        async def __aexit__(self, *a: object) -> None:
            return None

    monkeypatch.setattr(ingest_module, "get_session", _SessionCtx)
    # bulk_save_job_listings calls Prefect's get_run_logger; outside a flow
    # context it raises. Patch it to a stdlib logger so the test stays offline.
    import logging as _logging

    monkeypatch.setattr(
        ingest_module, "get_run_logger", lambda: _logging.getLogger("t")
    )

    stamp_mock = AsyncMock()
    monkeypatch.setattr(ingest_module, "_stamp_provenance", stamp_mock)

    saved = await bulk_save_job_listings(
        listings,
        existing_ids_cache=set(),  # none are duplicates
        search_query="ai engineer",
        search_location="Remote",
    )

    assert saved == 2
    # The provenance helper was invoked with the expected args.
    assert stamp_mock.await_count == 1
    kwargs = stamp_mock.await_args.kwargs
    assert kwargs["source"] == "greenhouse"
    assert sorted(kwargs["external_ids"]) == ["a", "b"]
    assert kwargs["dedup_hashes"] == expected_hashes
    assert kwargs["search_query"] == "ai engineer"
    assert kwargs["search_location"] == "Remote"
    assert kwargs["touch_first_seen"] is True


@pytest.mark.asyncio
async def test_stamp_provenance_issues_update_with_first_and_last_seen() -> None:
    """_stamp_provenance writes first_seen/last_seen + search_query/location."""
    session = MagicMock()
    session.execute = AsyncMock()

    await _stamp_provenance(
        session,
        source="greenhouse",
        external_ids=["x1"],
        dedup_hashes={"x1": "deadbeef"},
        search_query="python",
        search_location="Berlin",
        touch_first_seen=True,
    )

    assert session.execute.await_count == 1
    stmt, params = session.execute.await_args.args
    sql = str(stmt)
    assert "first_seen = COALESCE(first_seen, NOW())" in sql
    assert "last_seen = NOW()" in sql
    assert "dedup_hash" in sql
    assert "search_query" in sql
    assert "search_location" in sql
    assert params["source"] == "greenhouse"
    assert params["eids"] == ["x1"]
    assert params["hashes"] == ["deadbeef"]
    assert params["search_query"] == "python"
    assert params["search_location"] == "Berlin"


@pytest.mark.asyncio
async def test_stamp_provenance_duplicates_preserve_first_seen() -> None:
    """When touch_first_seen=False the UPDATE must NOT reset first_seen."""
    session = MagicMock()
    session.execute = AsyncMock()

    await _stamp_provenance(
        session,
        source="greenhouse",
        external_ids=["dup-1"],
        dedup_hashes={"dup-1": "h1"},
        search_query=None,
        search_location=None,
        touch_first_seen=False,
    )
    stmt, _ = session.execute.await_args.args
    sql = str(stmt)
    # first_seen must be a no-op; last_seen is still bumped.
    assert "first_seen = first_seen" in sql
    assert "last_seen = NOW()" in sql


def test_generate_job_id_is_stable_and_normalized() -> None:
    """Canonical hash is case/whitespace-insensitive per ADR-011."""
    a = generate_job_id("AI Engineer", "Acme Inc.", "Berlin, DE")
    b = generate_job_id("  ai engineer ", "acme inc.", "berlin, de")
    c = generate_job_id("AI Engineer", "Acme Inc.", "Berlin, DE")
    assert a == b == c
    assert len(a) == 64  # sha256 hex
