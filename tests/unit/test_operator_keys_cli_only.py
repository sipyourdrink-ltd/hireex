"""Installation-wide keys never serve a user-facing call (review round 2).

``OPENROUTER_API_KEY`` and ``OPENAI_API_KEY`` may be set in the environment
of every process here. User-facing paths ignore them; only a CLI or
evaluation command that opts in (``HIREEX_ALLOW_OPERATOR_KEY_FOR_CLI=1`` or
``--use-operator-key``) may use them, and ``web`` (the API) never does.
"""

from __future__ import annotations

import contextvars
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
from typing import Any

import httpx
import pytest

from core.config import Settings
from core.llm import operator_key
from core.llm.backends import openrouter as ormod
from core.llm.errors import UserApiKeyMissingError
from core.semantic import embedder

_REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def operator_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-installation-wide")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-installation-wide")
    monkeypatch.setattr(
        ormod, "load_user_settings", lambda *_a, **_k: {"openrouter_api_key": ""}
    )


def test_user_less_backend_is_refused_even_with_the_env_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(operator_key.FLAG_ENV, "1")  # the API process ignores it
    with pytest.raises(operator_key.OperatorKeyNotAllowedError):
        ormod.OpenRouterBackend(Settings(), user_id=None)


def test_user_without_a_key_never_falls_back_to_the_env_key() -> None:
    with pytest.raises(UserApiKeyMissingError):
        ormod.OpenRouterBackend(
            Settings(), user_id="00000000-0000-4000-8000-00000000000a"
        )


@pytest.mark.asyncio
async def test_llm_route_ignores_the_env_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """With env keys set, a user without a key still has AI features off."""
    from api.main import app
    from api.routes import settings_llm

    monkeypatch.setattr(settings_llm, "load_user_settings", lambda *_a, **_k: {})
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        status = await c.get("/api/local-models/status")
        keys = await c.get("/settings/keys")
    assert status.status_code == 200, status.text
    assert status.json()["mode"] == "none"
    assert status.json()["available"] is False
    assert keys.json()["openrouter"] == {
        "key_set": False,
        "enabled": False,
        "used_for": "AI provider (own key)",
        "notice": None,
    }


def test_openai_embedder_needs_the_cli_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIREEX_EMBEDDER", "openai")
    monkeypatch.setattr(embedder, "_resolve_embedder_name", lambda: "openai")
    assert isinstance(embedder.get_embedder(), embedder.FastEmbedEmbedder)
    with pytest.raises(operator_key.OperatorKeyNotAllowedError):
        embedder.OpenAIEmbedder()


def _load_cli() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "hireex_cli_main", _REPO / "__main__.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("argv", "env_flag", "allowed"),
    [
        (["eval"], None, False),
        (["eval"], "1", True),
        (["eval", "--use-operator-key"], None, True),
        (["web"], "1", False),
        (["web", "--use-operator-key"], None, False),
    ],
)
def test_cli_opt_in(
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    env_flag: str | None,
    allowed: bool,
) -> None:
    cli = _load_cli()
    seen: list[Any] = []
    monkeypatch.setattr(
        cli, "app", lambda: seen.append(operator_key.operator_key_allowed())
    )
    monkeypatch.setattr(sys, "argv", ["__main__.py", *argv])
    if env_flag is None:
        monkeypatch.delenv(operator_key.FLAG_ENV, raising=False)
    else:
        monkeypatch.setenv(operator_key.FLAG_ENV, env_flag)
    # main() also sets the admin-tool marker; keep it out of this context.
    contextvars.copy_context().run(cli.main)
    assert seen == [allowed]
    assert "--use-operator-key" not in sys.argv
