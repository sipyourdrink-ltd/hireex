"""End-to-end smoke for ``/agent/{start,stop,status,metrics}`` (A-16, pre-MT-11).

Skipped at module level after MT-11: the in-process
``app.state.agent_coordinator`` slot and ``_build_coordinator`` factory
were replaced by the RQ-backed dispatcher in :mod:`core.runners`. New
e2e coverage lands alongside the integration suite — see
``tests/integration/test_runner_cancel.py`` for the cancel round-trip.
"""

from __future__ import annotations

import pytest

pytest.skip(
    "Legacy A-16 e2e targets the pre-MT-11 in-process coordinator; "
    "see tests/integration/test_runner_cancel.py for the new harness.",
    allow_module_level=True,
)

import asyncio  # noqa: E402
from typing import Any  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

import httpx  # noqa: E402

from api.main import app  # noqa: E402
from api.routes import agent as agent_route  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


class _FakeCoordinator:
    """Stand-in coordinator: runs forever until ``stop()`` is awaited."""

    def __init__(self) -> None:
        self._stop_event = asyncio.Event()
        self._pause_event = asyncio.Event()
        self._pause_event.set()
        self.scheduler = MagicMock()
        self.scheduler.__len__ = lambda _self: 0  # type: ignore[assignment]

    async def run_daemon(self) -> None:
        await self._stop_event.wait()

    async def run_session(self) -> Any:
        await self._stop_event.wait()
        return None

    async def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()

    async def pause(self) -> None:
        self._pause_event.clear()

    async def resume(self) -> None:
        self._pause_event.set()


@pytest.fixture
def fake_coordinator(monkeypatch: pytest.MonkeyPatch) -> _FakeCoordinator:
    """Patch ``_build_coordinator`` to return a singleton fake."""
    fake = _FakeCoordinator()
    monkeypatch.setattr(agent_route, "_build_coordinator", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def _reset_app_slot() -> Any:
    """Clear ``app.state.agent_coordinator`` before + after each test."""
    app.state.agent_coordinator = None
    yield
    slot = getattr(app.state, "agent_coordinator", None)
    app.state.agent_coordinator = None
    if slot is not None:
        task: asyncio.Task[Any] = slot["task"]
        if not task.done():
            task.cancel()


async def test_agent_start_stop_status_metrics_smoke(
    fake_coordinator: _FakeCoordinator,
) -> None:
    """``/start`` → 202, ``/status`` → running, ``/stop`` → 200, metrics text."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        # Start.
        start_resp = await client.post("/agent/start?mode=daemon")
        assert start_resp.status_code == 202, start_resp.text
        body = start_resp.json()
        assert body["mode"] == "daemon"
        assert body["run_id"]
        assert "started_at" in body

        # Status — running=true while the fake task is awaiting stop.
        status_resp = await client.get("/agent/status")
        assert status_resp.status_code == 200, status_resp.text
        status_body = status_resp.json()
        assert status_body["running"] is True
        assert status_body["mode"] == "daemon"

        # Metrics — Prometheus text exposition. Tolerate the
        # "prometheus_client not installed" branch with a non-empty
        # body so we don't false-fail in stripped environments.
        metrics_resp = await client.get("/agent/metrics")
        assert metrics_resp.status_code == 200, metrics_resp.text
        assert metrics_resp.text  # non-empty payload

        # Stop.
        stop_resp = await client.post("/agent/stop")
        assert stop_resp.status_code == 200, stop_resp.text
        assert "stopped_at" in stop_resp.json()

        # Status — running=false after the slot's task completes.
        status_after = await client.get("/agent/status")
        assert status_after.status_code == 200, status_after.text
        assert status_after.json()["running"] is False
