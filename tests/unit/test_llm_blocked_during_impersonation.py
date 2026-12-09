"""No model call while an admin impersonates a user (review M2).

Such a call would run on the impersonated user's own provider key. The
API refuses LLM routes with 403 ``llm_blocked_during_impersonation``
before any work is queued, and the backend refuses at construction and
on every call while the request marker is set.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
import contextvars
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest

from api.dependencies import get_db
from api.deps.auth import forbid_llm_during_impersonation, get_current_user
from api.main import app
from api.routes import settings as settings_route
from core.db.models import User
from core.llm.backends import openrouter as ormod
from core.llm.errors import LLMBlockedDuringImpersonationError
from core.llm.impersonation import (
    impersonation_actor,
    refuse_llm_during_impersonation,
    set_impersonation_actor,
)

_KIND = "llm_blocked_during_impersonation"


def _settings() -> Any:
    return SimpleNamespace(
        openrouter=SimpleNamespace(
            api_key="sk-or-operator-should-not-be-used",
            base_url="https://llm.invalid/api/v1",
            model_default="model/default",
            model_fallback="model/fallback",
        ),
        agent=SimpleNamespace(llm=SimpleNamespace(fallback_chain=())),
    )


def _impersonated_user() -> User:
    admin = User(id=uuid4(), email="admin@example.com", is_admin=True, plan="pro")
    target = User(id=uuid4(), email="target@example.com", is_admin=False, plan="pro")
    target._real_user = admin  # type: ignore[attr-defined]
    return target


def _in_impersonated_context(fn: Any) -> Any:
    """Run ``fn`` in a copied context with the impersonation marker set."""

    def _run() -> Any:
        set_impersonation_actor("admin-1")
        return fn()

    return contextvars.copy_context().run(_run)


# --------------------------------------------------------------------------- #
# Backend-construction layer.
# --------------------------------------------------------------------------- #


def test_marker_defaults_to_off() -> None:
    assert impersonation_actor() is None
    refuse_llm_during_impersonation()  # no raise


def test_backend_constructor_refuses_under_impersonation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups: list[Any] = []

    def _load(*args: Any, **_kwargs: Any) -> dict[str, Any]:
        lookups.append(args)
        return {"openrouter_api_key": "sk-or-user-own"}

    monkeypatch.setattr(ormod, "load_user_settings", _load)
    with pytest.raises(LLMBlockedDuringImpersonationError):
        _in_impersonated_context(
            lambda: ormod.OpenRouterBackend(_settings(), user_id=uuid4())
        )
    # Refused before the user's key was even read.
    assert lookups == []
    # The marker did not leak out of the impersonated context.
    ormod.OpenRouterBackend(_settings(), user_id=uuid4())


@pytest.mark.asyncio
async def test_backend_bearer_refuses_under_impersonation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backend built outside the request still cannot call inside it."""
    monkeypatch.setattr(
        ormod,
        "load_user_settings",
        lambda *a, **k: {"openrouter_api_key": "sk-or-user-own"},
    )
    backend = ormod.OpenRouterBackend(_settings(), user_id=uuid4())
    assert await backend._resolve_bearer() == "sk-or-user-own"

    async def _call() -> str:
        set_impersonation_actor("admin-1")
        return await backend._resolve_bearer()

    with pytest.raises(LLMBlockedDuringImpersonationError):
        await asyncio.create_task(_call(), context=contextvars.copy_context())
    await backend.aclose()


_LOCAL_ROW = {
    "backend": "ollama",
    "llm_local_base_url": "http://localhost:11434",
    "llm_local_model": "llama3.2",
}


def _recording_client(seen: list[str]) -> httpx.AsyncClient:
    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/api/chat":  # Ollama's native chat (local calls)
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "OK"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    return httpx.AsyncClient(transport=httpx.MockTransport(_handler))


def test_local_backend_constructor_refuses_under_impersonation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups: list[Any] = []
    monkeypatch.setattr(
        ormod, "load_user_settings", lambda *a, **k: lookups.append(a) or _LOCAL_ROW
    )
    with pytest.raises(LLMBlockedDuringImpersonationError):
        _in_impersonated_context(
            lambda: ormod.OpenRouterBackend(_settings(), user_id=uuid4())
        )
    assert lookups == []


@pytest.mark.asyncio
async def test_local_backend_refuses_each_call_under_impersonation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Local mode sends no key, yet every call still checks the marker."""
    monkeypatch.setattr(ormod, "load_user_settings", lambda *a, **k: dict(_LOCAL_ROW))
    seen: list[str] = []
    backend = ormod.OpenRouterBackend(
        _settings(), user_id=uuid4(), client=_recording_client(seen)
    )
    assert backend._local
    assert await backend._auth_header() == {}

    async def _call() -> str:
        set_impersonation_actor("admin-1")
        return await backend.complete_text_chain(prompt="hello")

    with pytest.raises(LLMBlockedDuringImpersonationError):
        await asyncio.create_task(_call(), context=contextvars.copy_context())
    assert seen == []
    await backend.aclose()


@pytest.mark.asyncio
async def test_local_model_check_refuses_under_impersonation() -> None:
    from core.llm import local

    seen: list[str] = []
    client = _recording_client(seen)

    async def _check() -> tuple[bool, str]:
        set_impersonation_actor("admin-1")
        return await local.check_local_model(
            "http://localhost:11434", "llama3.2", client=client
        )

    with pytest.raises(LLMBlockedDuringImpersonationError):
        await asyncio.create_task(_check(), context=contextvars.copy_context())
    assert seen == []
    assert await local.check_local_model(
        "http://localhost:11434", "llama3.2", client=client
    ) == (True, "llama3.2 answered.")
    assert len(seen) == 1
    await client.aclose()


# --------------------------------------------------------------------------- #
# API layer.
# --------------------------------------------------------------------------- #


@pytest.fixture
def impersonating() -> Iterator[None]:
    """Resolve every request as a target user with an admin behind it."""

    async def _none() -> AsyncIterator[None]:
        yield None

    app.dependency_overrides[get_current_user] = _impersonated_user
    app.dependency_overrides[get_db] = _none
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def no_backend(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record any backend construction or queued scoring work."""
    built: list[Any] = []

    class _Recorder:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            built.append(kwargs)

    for module in (
        "api.routes.settings",
        "api.routes.auto_profile",
        "api.routes.onboarding",
    ):
        monkeypatch.setattr(f"{module}.OpenRouterBackend", _Recorder)
    from api.routes import rescore as rescore_route, score as score_route

    async def _queued(*args: Any, **kwargs: Any) -> None:
        built.append(("queued", args, kwargs))

    monkeypatch.setattr(score_route, "_run_score", _queued)
    monkeypatch.setattr(rescore_route, "_run_rescore", _queued)
    return built


_LLM_ROUTES = [
    ("POST", "/score/run", {}),
    ("POST", "/score/rescore-one", {"job_id": 1, "model": "model/x"}),
    ("POST", "/rescore", {"ids": [1]}),
    ("POST", "/settings/generate/search_queries", None),
    ("POST", "/onboarding/classify_archetype_text", {"text": "resume text"}),
    ("POST", "/triage/refresh", None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body"), _LLM_ROUTES)
async def test_llm_routes_return_403_while_impersonating(
    impersonating: None,
    no_backend: list[Any],
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.request(method, path, json=body)
    assert r.status_code == 403, (path, r.status_code, r.text)
    assert r.json()["detail"]["kind"] == _KIND
    assert "impersonating" in r.json()["detail"]["detail"]
    assert no_backend == []


@pytest.mark.asyncio
async def test_auto_profile_returns_403_while_impersonating(
    impersonating: None,
    no_backend: list[Any],
) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/settings/auto_profile",
            files={"files": ("cv.txt", b"resume text", "text/plain")},
        )
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["kind"] == _KIND
    assert no_backend == []


@pytest.mark.asyncio
async def test_local_model_test_route_returns_403_while_impersonating(
    impersonating: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``POST /settings/llm/local/test`` runs a model: refused, no request sent."""
    from core.llm import local

    seen: list[str] = []
    monkeypatch.setattr(local, "_client", lambda _timeout: _recording_client(seen))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(
            "/settings/llm/local/test",
            json={"base_url": "http://localhost:11434", "model": "llama3.2"},
        )
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["kind"] == _KIND
    assert seen == []


@pytest.mark.asyncio
async def test_forbid_dependency_passes_for_a_plain_user() -> None:
    user = User(id=uuid4(), email="user@example.com", is_admin=False, plan="pro")
    assert await forbid_llm_during_impersonation(user) is user
    with pytest.raises(LLMBlockedDuringImpersonationError):
        await forbid_llm_during_impersonation(_impersonated_user())


@pytest.mark.asyncio
async def test_backend_refusal_maps_to_403_even_without_the_route_guard(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    """Defence in depth: with the route guard bypassed, the backend still refuses."""
    profile = tmp_path / "candidate_profile.toml"
    profile.write_text('[candidateProfile]\nname = "x"\n', encoding="utf-8")
    monkeypatch.setattr(settings_route, "_resolve_profile_path", lambda _uid: profile)
    monkeypatch.setattr(settings_route, "get_settings_for_user", lambda _e: _settings())
    lookups: list[Any] = []
    monkeypatch.setattr(
        ormod, "load_user_settings", lambda *a, **k: lookups.append(a) or {}
    )

    async def _user_with_marker() -> User:
        # What ``get_current_user`` does on an impersonated request.
        set_impersonation_actor("admin-1")
        return _impersonated_user()

    async def _none() -> AsyncIterator[None]:
        yield None

    async def _no_guard() -> None:
        return None

    app.dependency_overrides[get_current_user] = _user_with_marker
    app.dependency_overrides[get_db] = _none
    app.dependency_overrides[forbid_llm_during_impersonation] = _no_guard
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.post("/settings/generate/search_queries")
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(forbid_llm_during_impersonation, None)
        set_impersonation_actor(None)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["kind"] == _KIND
    assert lookups == []
