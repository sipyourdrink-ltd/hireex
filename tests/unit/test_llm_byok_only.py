"""LLM calls for a user run only on that user's own provider key.

There is no operator-key fallback and no metered resale: a user-scoped
backend without a stored user key raises :class:`UserApiKeyMissingError`,
and routes that queue LLM work check for the key up front and answer 400
(``kind = "llm_key_missing"``) instead of failing in the background.
Bearer refresh behaviour is covered by ``test_openrouter_byok_gate.py``
and ``test_byok_revocation_propagates.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

from core.llm.errors import UserApiKeyMissingError


def _settings(operator_key: str = "sk-or-operator-should-not-be-used") -> Any:
    return SimpleNamespace(
        openrouter=SimpleNamespace(
            api_key=operator_key,
            base_url="https://openrouter.ai/api/v1",
            model_default="model/default",
            model_fallback="model/fallback",
        ),
        agent=SimpleNamespace(llm=SimpleNamespace(fallback_chain=())),
    )


def test_user_scoped_backend_without_key_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No user key → error, even when an operator key is configured."""
    from core.llm.backends import openrouter as ormod

    monkeypatch.setattr(
        ormod,
        "load_user_settings",
        lambda *a, **k: {"openrouter_api_key": None},
    )
    with pytest.raises(UserApiKeyMissingError) as excinfo:
        ormod.OpenRouterBackend(_settings(), user_id=uuid4())
    assert "add your model-provider API key in settings" in str(excinfo.value)


def test_backend_has_no_resale_budget_or_pricing_hooks() -> None:
    """The rack-rate budget cap and per-call cost audit are gone."""
    from core.llm.backends import openrouter as ormod

    for name in ("_tier_rack_cents", "_resolve_chain_budget_cents"):
        assert not hasattr(ormod, name), name
    assert not hasattr(ormod.OpenRouterBackend, "_audit_failed_tier")
    assert not hasattr(ormod.OpenRouterBackend, "_maybe_warn_default_model_paid")


@pytest.mark.asyncio
async def test_require_user_llm_key() -> None:
    """The route-level pre-check raises without a stored key, passes with one."""
    from core.settings_store import require_user_llm_key

    def _session(
        value: Any, backend: str | None = None, model: str | None = None
    ) -> Any:
        result = MagicMock()
        result.first.return_value = None if value is None else (value, backend, model)
        session = MagicMock()
        session.execute = AsyncMock(return_value=result)
        return session

    with pytest.raises(UserApiKeyMissingError):
        await require_user_llm_key(_session(None), uuid4())
    with pytest.raises(UserApiKeyMissingError):
        await require_user_llm_key(_session("   "), uuid4())
    await require_user_llm_key(_session("sk-or-user-own"), uuid4())
    # Local models need no key, but a chosen model.
    await require_user_llm_key(_session("", "ollama", "llama3.2"), uuid4())
    with pytest.raises(UserApiKeyMissingError):
        await require_user_llm_key(_session("", "ollama", None), uuid4())
    # Mode "none" switches AI features off even with a stored key.
    with pytest.raises(UserApiKeyMissingError):
        await require_user_llm_key(_session("sk-or-user-own", "none"), uuid4())


@pytest.mark.asyncio
async def test_score_run_without_user_key_returns_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``POST /score/run`` answers 400 ``llm_key_missing`` and queues nothing."""
    from api.dependencies import get_db
    from api.main import app
    from api.routes import score as score_route

    flow = AsyncMock(return_value={"scored": 0, "failed": 0})
    monkeypatch.setattr(score_route, "score_jobs", flow)

    result = MagicMock()
    result.first.return_value = None
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    async def _gen():  # type: ignore[no-untyped-def]
        yield session

    app.dependency_overrides[get_db] = _gen
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post("/score/run", json={})
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["kind"] == "llm_key_missing"
    flow.assert_not_called()
