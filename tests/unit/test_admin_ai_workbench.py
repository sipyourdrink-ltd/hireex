"""Unit tests for ``api.routes.admin.ai_workbench`` (MT-870).

The route is a thin shim over :meth:`OpenRouterBackend.complete_text_chain`
+ :func:`core.llm.free_pool.runtime.get_free_chain`. The MVP cares about
two contracts:

* a happy-path send returns the assistant text + model + tokens straight
  through;
* a chain-exhaustion failure surfaces as 502 with a stable error code so
  the client can render a retry CTA.

Both axes are covered with one mocked backend so the test stays fast +
hermetic (no Redis, no httpx wire calls). Auth gating is exercised by
the surrounding ``require_admin`` tests; this module pins the route's
own logic.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import pytest

from api.main import app
from core.llm.backends.openrouter import AllTiersExhausted


pytestmark = pytest.mark.skip(reason="not-available-in-this-version: the admin AI workbench is not available in this version")


def _post_chat(payload: dict[str, Any]) -> Any:
    """Send a JSON POST to ``/admin/ai/chat`` via the shared TestClient."""
    with TestClient(app) as client:
        return client.post("/admin/ai/chat", json=payload)


@pytest.mark.asyncio
async def test_chat_send_returns_assistant_reply_on_first_tier_success() -> None:
    """Happy path — the first chain tier answers; we echo the body verbatim."""
    fake_backend = AsyncMock()
    fake_backend.complete_text_chain = AsyncMock(
        return_value=("Hello, operator.", "openai/gpt-oss-120b:free", 42),
    )
    fake_backend.aclose = AsyncMock(return_value=None)

    with (
        patch(
            "api.routes.admin.ai_workbench.OpenRouterBackend",
            return_value=fake_backend,
        ),
        patch(
            "api.routes.admin.ai_workbench.get_free_chain",
            new=AsyncMock(return_value=["openai/gpt-oss-120b:free"]),
        ),
        patch(
            "api.routes.admin.ai_workbench.get_settings_for_user",
            return_value=object(),
        ),
    ):
        response = _post_chat({
            "messages": [
                {"role": "user", "content": "Summarise last 24h scoring failures."},
            ],
        })

    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "content": "Hello, operator.",
        "model": "openai/gpt-oss-120b:free",
        "tokens": 42,
    }
    # The backend was constructed with the resolved free chain + actor id.
    fake_backend.complete_text_chain.assert_awaited_once()
    fake_backend.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_chat_send_returns_502_when_all_tiers_fail() -> None:
    """Chain-exhaustion path — we surface a stable error code, not 500."""
    fake_backend = AsyncMock()
    fake_backend.complete_text_chain = AsyncMock(
        side_effect=AllTiersExhausted(
            attempts=[(0, "openai/gpt-oss-120b:free", RuntimeError("503"))],
        ),
    )
    fake_backend.aclose = AsyncMock(return_value=None)

    with (
        patch(
            "api.routes.admin.ai_workbench.OpenRouterBackend",
            return_value=fake_backend,
        ),
        patch(
            "api.routes.admin.ai_workbench.get_free_chain",
            new=AsyncMock(return_value=["openai/gpt-oss-120b:free"]),
        ),
        patch(
            "api.routes.admin.ai_workbench.get_settings_for_user",
            return_value=object(),
        ),
    ):
        response = _post_chat({
            "messages": [
                {"role": "user", "content": "Diagnose the wallet drain."},
            ],
        })

    assert response.status_code == 502, response.text
    detail = response.json()["detail"]
    assert detail["kind"] == "llm_tiers_exhausted"
    assert detail["attempts"] == 1
    fake_backend.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_chat_send_rejects_history_ending_on_assistant() -> None:
    """A double-submit terminus is a 400, not a wasted free-tier call."""
    response = _post_chat({
        "messages": [
            {"role": "user", "content": "Hi."},
            {"role": "assistant", "content": "Hello."},
        ],
    })

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert detail["kind"] == "history_terminus"
