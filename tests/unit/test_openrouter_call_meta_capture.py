"""MT-892: ``OpenRouterBackend`` captures the OR generation id + token split.

The backend writes ``(prompt_tokens, completion_tokens, generation_id)``
into a per-asyncio-Task ``ContextVar`` after every successful HTTP-200
``/chat/completions`` body parse. The scoring worker pops the var to
record token usage on the score row. These tests pin the contract so a
future refactor cannot regress it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import BaseModel
import pytest

# User-less backend mechanics: run as an opted-in CLI command (review).
pytestmark = pytest.mark.usefixtures("operator_cli")


class _DummyScore(BaseModel):
    """Minimal pydantic shape the backend's ``response_format=json_object`` parser accepts."""

    score: int


def _ok_body(
    *,
    content: str = '{"score": 7}',
    gen_id: str | None = "gen_abc123",
    prompt_tokens: int | None = 5800,
    completion_tokens: int | None = 400,
) -> dict[str, Any]:
    """Build a canned OR HTTP-200 body."""
    body: dict[str, Any] = {
        "choices": [{"message": {"content": content}}],
    }
    if gen_id is not None:
        body["id"] = gen_id
    usage: dict[str, int] = {}
    if prompt_tokens is not None:
        usage["prompt_tokens"] = prompt_tokens
    if completion_tokens is not None:
        usage["completion_tokens"] = completion_tokens
    if usage:
        usage["total_tokens"] = (prompt_tokens or 0) + (completion_tokens or 0)
        body["usage"] = usage
    return body


def _build_backend(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Construct an OpenRouterBackend with stubbed dependencies.

    ``Settings`` and ``load_user_settings`` are heavy + DB-bound; we
    stub them for the unit-test surface so the backend can be built
    without real config / DB. The HTTP layer is patched per-test.
    """
    from core.cache import redis_helper
    from core.llm.backends import openrouter as ormod

    monkeypatch.setattr(ormod, "load_user_settings", lambda *a, **k: {})
    # Keep the tests hermetic: a reachable local Redis would otherwise
    # serve a cached body from an earlier test and skip the wire call
    # whose metadata these tests inspect.
    monkeypatch.setattr(
        redis_helper.cache,
        "get_llm_response",
        AsyncMock(return_value=None),
        raising=False,
    )
    monkeypatch.setattr(
        redis_helper.cache,
        "set_llm_response",
        AsyncMock(return_value=None),
        raising=False,
    )

    class _Stub:
        # Operator-run (``user_id=None``) construction reads the
        # deployment key; user-scoped calls never do.
        api_key = "sk-or-test-operator"
        base_url = "https://openrouter.ai/api/v1"
        model_default = "openai/gpt-5-mini"
        model_fallback = "openai/gpt-5-mini"

    class _Settings:
        openrouter = _Stub()
        agent = SimpleNamespace(llm=SimpleNamespace(fallback_chain=()))

    backend = ormod.OpenRouterBackend(
        _Settings(),  # type: ignore[arg-type]
        client=httpx.AsyncClient(),
        model_default="openai/gpt-5-mini",
        model_fallback=None,
    )
    return backend


@pytest.mark.asyncio
async def test_pop_last_call_meta_default_is_three_nones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fresh backend with no calls fired: pop returns ``(None, None, None)``."""
    backend = _build_backend(monkeypatch)
    try:
        meta = backend.pop_last_call_meta()
    finally:
        await backend.aclose()
    assert meta == (None, None, None)


@pytest.mark.asyncio
async def test_call_captures_id_prompt_and_completion_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful ``_call`` populates the ContextVar; pop returns the meta."""
    from core.llm.backends import openrouter as ormod

    backend = _build_backend(monkeypatch)

    body = _ok_body(
        content='{"score": 9}',
        gen_id="gen_xyz789",
        prompt_tokens=12500,
        completion_tokens=620,
    )

    async def _fake_post(
        self: httpx.AsyncClient, url: str, **_kw: Any
    ) -> httpx.Response:
        request = httpx.Request("POST", url)
        return httpx.Response(200, json=body, request=request)

    # Bypass the redis cache layer so every call goes to the wire.
    async def _no_cache(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)
    with patch.object(
        ormod, "_build_cache_key", return_value="x", create=True,
    ):
        try:
            await backend._call(
                "score this resume against this job",
                _DummyScore,
                model="openai/gpt-5-mini",
            )
        finally:
            await backend.aclose()

    pt, ct, gid = backend.pop_last_call_meta()
    assert pt == 12500
    assert ct == 620
    assert gid == "gen_xyz789"


@pytest.mark.asyncio
async def test_call_handles_missing_id_and_usage_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OR sometimes drops ``id`` / ``usage``; the ContextVar should be ``(None, None, None)`` not crash."""
    backend = _build_backend(monkeypatch)

    body: dict[str, Any] = {
        "choices": [{"message": {"content": '{"score": 1}'}}],
        # no "id", no "usage"
    }

    async def _fake_post(
        self: httpx.AsyncClient, url: str, **_kw: Any
    ) -> httpx.Response:
        request = httpx.Request("POST", url)
        return httpx.Response(200, json=body, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)
    try:
        await backend._call(
            "p",
            _DummyScore,
            model="openai/gpt-5-mini",
        )
    finally:
        await backend.aclose()

    assert backend.pop_last_call_meta() == (None, None, None)


@pytest.mark.asyncio
async def test_pop_resets_meta_so_second_pop_returns_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``pop_last_call_meta`` is a take-and-clear operation."""
    backend = _build_backend(monkeypatch)

    body = _ok_body(gen_id="gen_one_shot")

    async def _fake_post(
        self: httpx.AsyncClient, url: str, **_kw: Any
    ) -> httpx.Response:
        request = httpx.Request("POST", url)
        return httpx.Response(200, json=body, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)
    try:
        await backend._call("p", _DummyScore, model="openai/gpt-5-mini")
    finally:
        await backend.aclose()

    first = backend.pop_last_call_meta()
    assert first[2] == "gen_one_shot"
    second = backend.pop_last_call_meta()
    assert second == (None, None, None)


@pytest.mark.asyncio
async def test_concurrent_calls_do_not_clobber_each_others_meta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two parallel asyncio Tasks see only their own call's id (per-Task ContextVar).

    Pre-MT-892 a shared ``self._last_*`` instance attr would have been
    a single slot — concurrent ``_score_one`` invocations on a
    semaphore-bounded fan-out would race. The ``ContextVar`` makes
    each Task's slot independent.
    """
    backend = _build_backend(monkeypatch)

    # Each fake post returns a body whose id encodes the prompt so we
    # can prove which Task saw which response.
    async def _fake_post(
        self: httpx.AsyncClient, url: str, **kw: Any
    ) -> httpx.Response:
        body = kw.get("json") or {}
        prompt = body.get("messages", [{}])[0].get("content", "?")
        # tiny await to interleave the two Tasks
        await asyncio.sleep(0.01)
        request = httpx.Request("POST", url)
        return httpx.Response(
            200,
            json=_ok_body(
                content='{"score": 2}',
                gen_id=f"gen_{prompt}",
                prompt_tokens=100,
                completion_tokens=10,
            ),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)

    async def _one(prompt: str) -> tuple[int | None, int | None, str | None]:
        await backend._call(prompt, _DummyScore, model="openai/gpt-5-mini")
        return backend.pop_last_call_meta()

    try:
        results = await asyncio.gather(_one("alpha"), _one("beta"))
    finally:
        await backend.aclose()

    ids = sorted(r[2] or "" for r in results)
    assert ids == ["gen_alpha", "gen_beta"], ids
