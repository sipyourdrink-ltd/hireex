"""Unit tests for ``POST /rescore``.

We patch the route's ``score_jobs`` reference with an ``AsyncMock`` so no
real Prefect flow / OpenRouter traffic is triggered. ``BackgroundTasks``
are executed by ``ASGITransport`` after the response is produced.

MT-605: the route now consults ``job_scores`` to drop ids the caller
has no pivot for; tests stub the DB session so the ownership filter
returns either the full id list (caller "owns" the row) or a subset
(caller's selection had foreign ids).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from api.dependencies import get_db
from api.main import app
from api.routes import rescore as rescore_route


class _OwnedSession:
    """Pretend session whose SELECT returns ``(user, ids)`` pivots."""

    def __init__(self, *, owned_ids: list[int] | None = None) -> None:
        # When None, every queried id is treated as "owned" — preserves
        # the legacy contract for tests that don't care about the gate.
        self._owned_ids = owned_ids
        self.execute = AsyncMock(side_effect=self._execute)

    async def _execute(
        self,
        _stmt: Any,
        params: dict[str, Any] | None = None,
    ) -> MagicMock:
        ids = (params or {}).get("ids") or []
        keep = (
            ids if self._owned_ids is None else [i for i in ids if i in self._owned_ids]
        )
        result = MagicMock()
        result.mappings.return_value = [{"job_id": int(i)} for i in keep]
        return result

    async def commit(self) -> None:
        pass


def _override_db(session: _OwnedSession) -> None:
    async def _gen():  # type: ignore[no-untyped-def]
        yield session

    app.dependency_overrides[get_db] = _gen


def _clear_db_override() -> None:
    app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_rescore_accepts_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_flow = AsyncMock(return_value={"scored": 1, "failed": 0})
    monkeypatch.setattr(rescore_route, "score_jobs", mock_flow)
    _override_db(_OwnedSession(owned_ids=None))

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.post("/rescore", json={"ids": [1, 2, 3]})
    finally:
        _clear_db_override()
    assert resp.status_code == 202
    body = resp.json()
    assert body["accepted"] == 3
    assert body["flow_run_id"] is None
    # background task should have fired
    mock_flow.assert_awaited_once()
    kwargs = mock_flow.await_args.kwargs
    assert sorted(kwargs["ids"]) == [1, 2, 3]
    assert kwargs["model_override"] is None
    assert kwargs["one_pass"] is True


@pytest.mark.asyncio
async def test_rescore_passes_model_override(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_flow = AsyncMock(return_value={"scored": 0, "failed": 0})
    monkeypatch.setattr(rescore_route, "score_jobs", mock_flow)
    _override_db(_OwnedSession(owned_ids=None))

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.post(
                "/rescore",
                json={"ids": [42], "model_override": "minimax/minimax-m2.5"},
            )
    finally:
        _clear_db_override()
    assert resp.status_code == 202
    mock_flow.assert_awaited_once()
    assert mock_flow.await_args.kwargs["model_override"] == "minimax/minimax-m2.5"


@pytest.mark.asyncio
async def test_rescore_rejects_empty_ids() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/rescore", json={"ids": []})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_rescore_rejects_too_many_ids() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/rescore", json={"ids": list(range(201))})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_rescore_drops_unowned_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-605 regression: ids without a caller pivot are silently dropped.

    A free-tier user could otherwise pass arbitrary ids and trigger a
    paid-model rescore against a competitor's ATS-imported listing.
    """
    mock_flow = AsyncMock(return_value={"scored": 1, "failed": 0})
    monkeypatch.setattr(rescore_route, "score_jobs", mock_flow)
    # Caller owns 1 + 3, but the request also sends 2 + 4 (unowned).
    _override_db(_OwnedSession(owned_ids=[1, 3]))

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/rescore",
                json={"ids": [1, 2, 3, 4]},
            )
    finally:
        _clear_db_override()
    assert resp.status_code == 202
    body = resp.json()
    # Only 1 + 3 reach the flow.
    assert body["accepted"] == 2
    mock_flow.assert_awaited_once()
    assert sorted(mock_flow.await_args.kwargs["ids"]) == [1, 3]


@pytest.mark.asyncio
async def test_rescore_skips_flow_when_no_owned_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All-foreign id list 202s with ``accepted=0`` and never spawns a flow."""
    mock_flow = AsyncMock()
    monkeypatch.setattr(rescore_route, "score_jobs", mock_flow)
    _override_db(_OwnedSession(owned_ids=[]))

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/rescore",
                json={"ids": [99, 100]},
            )
    finally:
        _clear_db_override()
    assert resp.status_code == 202
    assert resp.json()["accepted"] == 0
    mock_flow.assert_not_called()
