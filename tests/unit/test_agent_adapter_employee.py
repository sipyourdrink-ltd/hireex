"""Unit tests for the A-09 employee-update signal adapter.

The v1 default is ``not_implemented=True`` (LinkedIn guest surface is
unreliable); tests exercise both the skip-path and the
concrete-URL path to prove the adapter still works when a caller
opts in.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from core.agents.adapters.employee_update import EmployeeUpdateSignalAdapter
from core.agents.metrics import reset_registry_for_tests

pytestmark = pytest.mark.asyncio

_URL = "https://example.com/profiles/alice"


class _AuditStub:
    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    async def write(
        self,
        *,
        event: str,
        ref_ids: dict[str, Any] | None = None,
        **_: Any,
    ) -> None:
        self.entries.append({"event": event, "ref_ids": ref_ids or {}})


class _StateStub:
    def __init__(
        self,
        *,
        cursor: datetime | None = None,
        existing_urls: set[str] | None = None,
    ) -> None:
        self._cursor = cursor
        self._existing = existing_urls or set()
        self.audit_log = _AuditStub()

    async def get_last_fired_ts(self, kind: str) -> datetime | None:
        return self._cursor

    async def signal_exists(
        self,
        *,
        url: str | None = None,
        raw_text: str | None = None,
    ) -> bool:
        return url in self._existing


@pytest.fixture(autouse=True)
def _reset_metrics() -> None:
    reset_registry_for_tests()


async def test_default_instance_is_not_implemented() -> None:
    """Default ctor → ``not_implemented=True`` — registry will skip it."""
    adapter = EmployeeUpdateSignalAdapter()
    assert adapter.not_implemented is True


async def test_default_instance_fetch_returns_empty() -> None:
    """``fetch`` on a not_implemented instance yields ``[]``."""
    adapter = EmployeeUpdateSignalAdapter()
    state = _StateStub()
    assert await adapter.fetch(state) == []


@respx.mock
async def test_configured_instance_happy_path() -> None:
    """With a live URL the adapter returns one signal."""
    respx.get(_URL).mock(
        return_value=httpx.Response(
            200,
            text="Alice joined Acme as VP Engineering",
        ),
    )
    adapter = EmployeeUpdateSignalAdapter(
        profile_urls=(_URL,),
        not_implemented=False,
    )
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert len(signals) == 1
    assert signals[0].url == _URL
    assert signals[0].signal_strength == pytest.approx(0.45)


@respx.mock
async def test_configured_instance_404_audits_and_empty() -> None:
    """Upstream 404 swallows errors + writes a ``signal_fetch_failed``."""
    respx.get(_URL).mock(return_value=httpx.Response(404))
    adapter = EmployeeUpdateSignalAdapter(
        profile_urls=(_URL,),
        not_implemented=False,
    )
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert signals == []
    assert state.audit_log.entries[0]["ref_ids"]["status"] == 404


@respx.mock
async def test_configured_instance_dedup_via_signal_exists() -> None:
    """Pre-seeded URL is filtered out."""
    respx.get(_URL).mock(return_value=httpx.Response(200, text="some text"))
    adapter = EmployeeUpdateSignalAdapter(
        profile_urls=(_URL,),
        not_implemented=False,
    )
    state = _StateStub(existing_urls={_URL})

    signals = await adapter.fetch(state)

    assert signals == []


@respx.mock
async def test_configured_instance_cursor_future_filters() -> None:
    """Cursor newer than ``now()`` drops every would-be signal."""
    respx.get(_URL).mock(
        return_value=httpx.Response(200, text="some text"),
    )
    adapter = EmployeeUpdateSignalAdapter(
        profile_urls=(_URL,),
        not_implemented=False,
    )
    state = _StateStub(cursor=datetime(2099, 1, 1, tzinfo=UTC))

    signals = await adapter.fetch(state)

    assert signals == []
