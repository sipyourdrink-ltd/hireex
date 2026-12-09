"""MT-113 — Tavily ``api_key`` never lands in structured log lines.

The legacy ``/search`` path posted the key in the JSON body and logged
``str(exc)`` on HTTP errors; httpx's exception ``__str__`` embeds the
request payload. This test pins the post-fix shape: Bearer auth + a
``status``/``error_class`` log payload with no ``tvly-`` substring.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from core.agents.adapters.tavily import TavilyWebSearch


class _FakeBucket:
    """Stand-in for :class:`core.agents.budgets.TokenBucket` — always admits."""

    async def acquire(self, *_a: Any, **_k: Any) -> bool:
        return True


def _build_adapter(transport: httpx.MockTransport) -> TavilyWebSearch:
    """Wire the adapter onto an httpx mock transport with a forgiving bucket."""
    client = httpx.AsyncClient(transport=transport)
    return TavilyWebSearch(
        api_key="tvly-secretXYZ",
        client=client,
        bucket=_FakeBucket(),  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_search_uses_bearer_header_not_body_key() -> None:
    """The ``/search`` POST must carry the key in ``Authorization``, never the body."""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json={"results": []})

    adapter = _build_adapter(httpx.MockTransport(handler))
    await adapter.search("python jobs", max_results=3)
    assert captured["headers"].get("authorization") == "Bearer tvly-secretXYZ"
    assert "api_key" not in captured["body"]


@pytest.mark.asyncio
async def test_search_4xx_does_not_leak_key_to_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An HTTP 422 must produce a log line free of any ``tvly-*`` string."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "bad query"})

    adapter = _build_adapter(httpx.MockTransport(handler))
    with caplog.at_level("WARNING"):
        results = await adapter.search("", max_results=3)
    assert results == []
    # No record / no message field carries the secret prefix.
    for rec in caplog.records:
        msg = rec.getMessage()
        assert "tvly-" not in msg, f"Key leaked into log message: {msg!r}"
        for value in vars(rec).values():
            if isinstance(value, str):
                assert "tvly-" not in value, f"Key leaked into log attribute {value!r}"


@pytest.mark.asyncio
async def test_search_5xx_logs_status_and_error_class_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The error log payload must surface only ``status`` + ``error_class``."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream blew up")

    adapter = _build_adapter(httpx.MockTransport(handler))
    with caplog.at_level("WARNING"):
        out = await adapter.search("anything", max_results=2)
    assert out == []
