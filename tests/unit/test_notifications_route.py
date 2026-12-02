"""MT-874 — unit tests for the notifications route.

The shared ``tests/conftest.py`` auto-overrides ``get_current_user``
on ``api.main.app`` with a synthetic admin (uuid4, plan=``free``)
so every non-auth test sees the gate as transparent. Routes that
need real auth assertions build their own ``FastAPI`` instance —
that's not the contract here. These tests therefore cover:

* Static contract: ``SEED_KINDS`` exposed, router prefix stable,
  migration chain intact (so a parallel agent's revision can't
  silently shadow the head).
* OpenAPI surface: every endpoint surfaces in ``/openapi.json``
  so the FE proxy + codegen can target stable paths.
* Endpoint shape under the stub: ``GET /notifications`` validates
  the ``before_id`` UUID format (400 on garbage) without touching
  the DB; ``POST /{id}/dismiss`` rejects a non-UUID id (422 from
  FastAPI's path validator).
"""

from __future__ import annotations

import importlib

import httpx
import pytest

from api.main import app
from api.routes import notifications as notifications_module

# ---------------------------------------------------------------------------
# Module shape
# ---------------------------------------------------------------------------


def test_seed_kinds_exposed_for_writers() -> None:
    """Backend writers must be able to import the seed enum without
    grepping the route file."""
    assert "score_drain_complete" in notifications_module.SEED_KINDS
    assert "wallet_low" in notifications_module.SEED_KINDS
    assert "paid_call_succeeded" in notifications_module.SEED_KINDS


def test_router_prefix_matches_contract() -> None:
    """Route prefix must be ``/notifications`` so the FE proxy
    rewrites in ``web/next.config.ts`` line up with the API."""
    assert notifications_module.router.prefix == "/notifications"


def test_migration_chain_intact() -> None:
    """The MVP migration must chain off the prior head so a fresh
    ``alembic upgrade head`` lands all four 2026-05-01 revisions in
    order. Importable without a live DB so this stays a unit test."""
    mig = importlib.import_module(
        "core.db.migrations.versions.2026_05_01_0004_notifications_table",
    )
    assert mig.revision == "2026_05_01_0004"
    assert mig.down_revision == "2026_05_01_0003"


# ---------------------------------------------------------------------------
# OpenAPI surface
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_openapi_lists_notification_endpoints() -> None:
    """Each endpoint must surface in ``/openapi.json`` so the FE codegen
    + the SSE proxy in ``web/next.config.ts`` can target stable paths."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/openapi.json")
    assert resp.status_code == 200
    paths = set(resp.json()["paths"].keys())
    assert {
        "/notifications",
        "/notifications/stream",
        "/notifications/{notification_id}/dismiss",
    }.issubset(paths)


# ---------------------------------------------------------------------------
# Validation gates (no DB required)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_before_id_must_be_uuid() -> None:
    """A garbage cursor must 400 BEFORE we hit the DB so a stale
    client-side localStorage value cannot crash the inbox query."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/notifications", params={"before_id": "not-a-uuid"})
    assert resp.status_code == 400
    body = resp.json()
    assert "before_id" in body.get("detail", "").lower()


@pytest.mark.asyncio
async def test_dismiss_rejects_non_uuid_path() -> None:
    """FastAPI's path validator must 422 a non-UUID id; the dismiss
    handler never sees a String that could spoof another row's PK."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/notifications/not-a-uuid/dismiss")
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_limit_query_bounds() -> None:
    """``limit`` is bounded ``[1, 200]`` so a malicious caller cannot
    drag a 100k-row inbox out of the DB on a single request."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/notifications", params={"limit": 0})
    assert resp.status_code == 422
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/notifications", params={"limit": 999})
    assert resp.status_code == 422
