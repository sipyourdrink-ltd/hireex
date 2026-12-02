"""MT-981 — :func:`core.billing.openrouter.fetch_generation_cost` retry surface.

Regression: pre-fix the retry loop ran with ``reraise=False`` and tenacity
wrapped the underlying ``OpenRouterManagementError`` in
``tenacity.RetryError`` after 3 consecutive 4xx/5xx attempts. The score
flow's ``except OpenRouterManagementError`` branch (best-effort cost
lookup) did not catch the wrapper, so a 404 from
``GET /api/v1/generation/{id}`` (eventual-consistency race after a
successful ``chat/completions``) escaped the call site, propagated up
through ``score_and_persist_with_wallet``, and aborted the score-persist
transaction. Result: the LLM ran, the score row was upserted, but the
session never committed and the row vanished. Drain stalled at
2026-05-01 14:40 UTC for ~3 hours.

The contract: :func:`fetch_generation_cost`'s docstring promises
``OpenRouterManagementError: After 3 consecutive failures.`` This test
pins that behaviour so a future tenacity / retry-shape edit cannot
silently regress to the wrapped form.
"""

from __future__ import annotations

import pytest
import tenacity

from core.billing.openrouter import (
    OpenRouterManagementError,
    fetch_generation_cost,
)


class _FakeResponse:
    """Minimal :class:`httpx.Response` stand-in for the 404 path."""

    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


class _FakeClient:
    """Async-context-managed stub returning a fixed 404 on every GET."""

    def __init__(self) -> None:
        self.calls = 0

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def get(self, *_a: object, **_kw: object) -> _FakeResponse:
        self.calls += 1
        return _FakeResponse(404, '{"error":{"message":"Not Found","code":404}}')


@pytest.mark.asyncio
async def test_fetch_generation_cost_raises_management_error_not_retry_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three consecutive 404s must surface as ``OpenRouterManagementError``.

    Pre-MT-981 the function raised ``tenacity.RetryError`` because the
    retry loop ran with ``reraise=False``. The score path's narrow
    ``except OpenRouterManagementError`` clause then leaked the wrapper
    and aborted the post-LLM commit. Locking the contract here means a
    future copy-paste of ``reraise=False`` flips the build red instead
    of stalling prod for hours.
    """
    fake = _FakeClient()
    monkeypatch.setattr("httpx.AsyncClient", lambda *_a, **_kw: fake)
    monkeypatch.setattr(
        "core.billing.openrouter._headers",
        lambda: {"Authorization": "Bearer test"},
    )
    monkeypatch.setattr(
        "core.billing.openrouter._base",
        lambda: "https://openrouter.ai/api/v1",
    )

    with pytest.raises(OpenRouterManagementError) as excinfo:
        await fetch_generation_cost("gen-test", timeout=0.01)
    # The message must carry the OR status + redacted body so operators
    # can triage the runbook signal.
    assert "404" in str(excinfo.value)
    # Tenacity's RetryError wrapper must NOT escape — its presence is the
    # exact bug shape this test pins down.
    assert not isinstance(excinfo.value, tenacity.RetryError)
    # Sanity check the retry loop actually fired three attempts.
    assert fake.calls == 3
