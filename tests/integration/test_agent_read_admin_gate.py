"""MT-604 regression: ``/agent/{companies,signals,queries,probes}`` reads.

The agent storage layer (``agent_companies`` / ``agent_signals`` /
``agent_queries`` / ``agent_probes``) has no ``user_id`` column, so a
per-tenant filter cannot yet be expressed at the SQL level. Until the
schema migration lands, the read endpoints are admin-only — otherwise
a free-tier sign-in scrapes every other tenant's tracked-company
shortlist, outreach signals, boolean queries (direct intent leak),
and LLM probe verdicts attributed to named companies.
"""

from __future__ import annotations

from uuid import uuid4

import httpx
import pytest

from api.deps.auth import get_current_user
from api.main import app
from core.db.models import User


def _free_user() -> User:
    return User(
        id=uuid4(),
        email="free@x",
        is_admin=False,
        plan="free",
    )


_READ_PATHS: tuple[str, ...] = (
    "/agent/companies",
    "/agent/companies/1",
    "/agent/companies/1/jobs",
    "/agent/signals",
    "/agent/queries",
    "/agent/queries/facets",
    "/agent/probes",
    "/agent/probes/facets",
    "/agent/logs/stream",
)


@pytest.mark.parametrize("path", _READ_PATHS)
@pytest.mark.asyncio
async def test_agent_reads_block_non_admin(path: str) -> None:
    """Every paginated/facet/logs read returns 403 for non-admin callers."""
    app.dependency_overrides[get_current_user] = _free_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get(path)
        assert resp.status_code == 403, (
            f"{path} must 403 for non-admin (got {resp.status_code})"
        )
    finally:
        # Restore the conftest stub for downstream tests.
        from tests.conftest import _stub_user as _restore

        app.dependency_overrides[get_current_user] = _restore
