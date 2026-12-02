"""Smoke tests for the ``/health`` endpoint."""

from __future__ import annotations

import httpx
import pytest

from api.main import app


@pytest.mark.asyncio
async def test_health_ok() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_openapi_lists_all_routes() -> None:
    """``/docs`` relies on ``/openapi.json``; confirm every router is mounted."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/openapi.json")
    assert resp.status_code == 200
    paths = set(resp.json()["paths"].keys())
    assert {
        "/health",
        "/jobs",
        "/jobs/{job_id}",
        "/jobs/{job_id}/action",
        "/settings",
        "/prompt/score",
        "/prompt/filter",
        "/rescore",
    }.issubset(paths)
