"""LLM calls for a user run only on that user's own provider key.

There is no operator-key fallback and no metered resale: a user-scoped
backend without a stored user key raises :class:`UserApiKeyMissingError`,
and routes that queue LLM work check for the key up front and answer 400
(``kind = "llm_key_missing"``) instead of failing in the background.
Bearer refresh behaviour is covered by ``test_openrouter_byok_gate.py``
and ``test_byok_revocation_propagates.py``.
"""

from __future__ import annotations

import contextvars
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


# --------------------------------------------------------------------------- #
# Review m4: the 400 path on the other LLM routes.
# --------------------------------------------------------------------------- #


def _no_key_session(*, owned_ids: list[int] | None = None) -> Any:
    """Session stub: the caller owns ``owned_ids`` and has no stored key."""
    result = MagicMock()
    result.first.return_value = None  # require_user_llm_key: no key
    result.scalar.return_value = 1  # rescore-one: the job is in the pivot
    result.mappings.return_value = [{"job_id": i} for i in (owned_ids or [])]
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    return session


async def _post(path: str, session: Any, **kwargs: Any) -> httpx.Response:
    from api.dependencies import get_db
    from api.main import app

    async def _gen():  # type: ignore[no-untyped-def]
        yield session

    app.dependency_overrides[get_db] = _gen
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await c.post(path, **kwargs)
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_rescore_one_without_user_key_returns_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.routes import score as score_route

    queued = AsyncMock()
    monkeypatch.setattr(score_route, "_run_rescore_one", queued)
    resp = await _post(
        "/score/rescore-one",
        _no_key_session(),
        json={"job_id": 7, "model": "vendor/model"},
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["kind"] == "llm_key_missing"
    queued.assert_not_called()


@pytest.mark.asyncio
async def test_rescore_without_user_key_returns_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.routes import rescore as rescore_route

    queued = AsyncMock()
    monkeypatch.setattr(rescore_route, "_run_rescore", queued)
    resp = await _post("/rescore", _no_key_session(owned_ids=[3]), json={"ids": [3]})
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["kind"] == "llm_key_missing"
    queued.assert_not_called()


@pytest.mark.asyncio
async def test_settings_generate_without_user_key_returns_400(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    """A synchronous LLM route: the backend constructor raises, mapped to 400."""
    from api.routes import settings as settings_route
    from core.llm.backends import openrouter as ormod

    profile = tmp_path / "candidate_profile.toml"
    profile.write_text('[candidateProfile]\nname = "x"\n', encoding="utf-8")
    monkeypatch.setattr(settings_route, "_resolve_profile_path", lambda _uid: profile)
    monkeypatch.setattr(settings_route, "get_settings_for_user", lambda _e: _settings())
    monkeypatch.setattr(
        ormod, "load_user_settings", lambda *a, **k: {"openrouter_api_key": None}
    )
    resp = await _post("/settings/generate/search_queries", _no_key_session())
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["kind"] == "llm_key_missing"


# --------------------------------------------------------------------------- #
# Review m3: the rescore-one model id is bounded and echoed as used.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["x" * 129, "vendor/model name", "model\n<script>"])
async def test_rescore_one_rejects_odd_model_ids(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
) -> None:
    from api.routes import score as score_route

    queued = AsyncMock()
    monkeypatch.setattr(score_route, "_run_rescore_one", queued)
    session = _no_key_session()
    resp = await _post(
        "/score/rescore-one", session, json={"job_id": 7, "model": model}
    )
    assert resp.status_code == 400, resp.text
    session.execute.assert_not_called()
    queued.assert_not_called()


@pytest.mark.asyncio
async def test_rescore_one_echoes_the_stripped_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.routes import score as score_route

    monkeypatch.setattr(score_route, "_run_rescore_one", AsyncMock())
    monkeypatch.setattr(score_route, "require_user_llm_key", AsyncMock())
    resp = await _post(
        "/score/rescore-one",
        _no_key_session(),
        json={"job_id": 7, "model": "  vendor/model:free  "},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["model"] == "vendor/model:free"


# --------------------------------------------------------------------------- #
# Review m2: usage is stamped with the model that answered.
# --------------------------------------------------------------------------- #


def test_pop_last_call_model_reports_the_answering_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.llm.backends import openrouter as ormod

    monkeypatch.setattr(
        ormod, "load_user_settings", lambda *a, **k: {"openrouter_api_key": "sk-or-own"}
    )
    backend = ormod.OpenRouterBackend(_settings(), user_id=uuid4())

    def _in_one_call() -> list[Any]:
        seen = [backend.pop_last_call_model()]
        ormod._capture_last_call_meta(
            {"id": "gen-1", "model": "model/fallback"},
            {"prompt_tokens": 3, "completion_tokens": 2},
        )
        seen.append(backend.pop_last_call_model())
        seen.append(backend.pop_last_call_model())
        backend.pop_last_call_meta()
        return seen

    # A copied context keeps the per-task slots out of other tests.
    seen = contextvars.copy_context().run(_in_one_call)
    assert seen == [None, "model/fallback", None]
