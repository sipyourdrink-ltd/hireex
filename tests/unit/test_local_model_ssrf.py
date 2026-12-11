"""Local-model address limits (review round 2, SSRF).

Always: http/https only, no redirects, short timeouts, and no link-local or
cloud-metadata target. The host name is resolved before every request and
each resolved address is checked, so a name that points at 169.254.169.254
is refused like the literal. Applies to ``/settings/llm*``,
``/api/local-models/*`` and the local backend itself. Offline: DNS is
patched and HTTP goes through ``httpx.MockTransport``.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from api.main import app
from api.routes import settings_llm
from core.config import _SETTINGS_CACHE
from core.llm import local
from core.llm.backends import openrouter as ormod

METADATA_NAME = "metadata.attacker.example"


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Patch name resolution: a table of host -> addresses."""
    table: dict[str, list[str]] = {
        "localhost": ["127.0.0.1"],
        METADATA_NAME: ["169.254.169.254"],
        "mixed.attacker.example": ["127.0.0.1", "169.254.169.254"],
        "v6meta.attacker.example": ["fd00:ec2::254"],
    }

    def _getaddrinfo(host: str, port: Any, *_a: Any, **_k: Any) -> list[Any]:
        addresses = table.get(host) or ([host] if _is_ip(host) else None)
        if addresses is None:
            raise socket.gaierror(f"unknown host {host}")
        return [
            (
                socket.AF_INET6 if ":" in a else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (a, port),
            )
            for a in addresses
        ]

    monkeypatch.setattr(local.socket, "getaddrinfo", _getaddrinfo)
    return table


@pytest.fixture
def lite(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("HIREEX_AUTH__LOCAL_SINGLE_USER", "true")
    monkeypatch.setenv("HIREEX_AUTH__COOKIE_SECURE", "false")
    _SETTINGS_CACHE.clear()
    yield
    _SETTINGS_CACHE.clear()


@pytest.fixture
def requests_seen(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["host"] == "localhost:11434"
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m"}]})
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "OK"}})

    monkeypatch.setattr(
        local,
        "_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(_handler), follow_redirects=False
        ),
    )
    return seen


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from core import settings_store

    row: dict[str, Any] = dict(settings_store._DEFAULTS)

    def _save(_uid: object, data: dict[str, Any]) -> None:
        row.update({k: v for k, v in data.items() if v is not None})

    monkeypatch.setattr(settings_llm, "load_user_settings", lambda *_a: dict(row))
    monkeypatch.setattr(settings_llm, "save_user_settings", _save)
    return row


async def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        return await c.request(method, path, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254",
        "http://169.254.1.1:11434",
        "http://[fe80::1]:11434",
        "http://[fd00:ec2::254]",
        "http://[::ffff:169.254.169.254]",
        f"http://{METADATA_NAME}:11434",
        "http://mixed.attacker.example:11434",
        "http://v6meta.attacker.example",
    ],
)
async def test_link_local_and_metadata_targets_are_refused(url: str) -> None:
    with pytest.raises(local.BlockedAddressError):
        await local.ensure_safe_target(url)


@pytest.mark.asyncio
async def test_ordinary_targets_pass() -> None:
    assert await local.ensure_safe_target("http://localhost:11434/v1") == (
        "http://localhost:11434"
    )
    assert await local.ensure_safe_target("https://10.0.0.5:8443") == (
        "https://10.0.0.5:8443"
    )


@pytest.mark.asyncio
async def test_unresolvable_host_is_a_clear_error() -> None:
    with pytest.raises(local.LocalModelError, match="Cannot resolve"):
        await local.ensure_safe_target("http://nowhere.invalid")


def test_scheme_and_timeouts() -> None:
    with pytest.raises(local.LocalModelError):
        local.normalize_base_url("gopher://localhost:11434")
    assert local.PROBE_TIMEOUT.connect == 2.0
    assert local.PROBE_TIMEOUT.read == 5.0
    assert local.TEST_TIMEOUT.connect == 2.0


@pytest.mark.asyncio
async def test_redirects_are_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["host"] == "localhost:11434"
        return httpx.Response(302, headers={"location": "http://169.254.169.254/"})

    monkeypatch.setattr(
        local,
        "_client",
        lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )
    with pytest.raises(local.LocalModelError, match="HTTP 302"):
        await local.list_local_models("http://localhost:11434")
    assert seen == ["http://127.0.0.1:11434/v1/models"]


_META = f"http://{METADATA_NAME}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        (
            "PUT",
            "/settings/llm",
            {
                "json": {
                    "mode": "local",
                    "local": {"base_url": "http://169.254.169.254"},
                }
            },
        ),
        ("GET", "/settings/llm/local/models", {"params": {"base_url": _META}}),
        (
            "POST",
            "/settings/llm/local/test",
            {"json": {"base_url": _META, "model": "m"}},
        ),
        ("POST", "/api/local-models/test", {"json": {"base_url": _META, "model": "m"}}),
        (
            "POST",
            "/api/local-models/test",
            {"json": {"base_url": "http://[fd00:ec2::254]", "model": "m"}},
        ),
    ],
)
async def test_routes_refuse_metadata_targets(
    lite: None,
    store: dict[str, Any],
    requests_seen: list[str],
    method: str,
    path: str,
    kwargs: dict[str, Any],
) -> None:
    r = await _call(method, path, **kwargs)
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["kind"] == "blocked_address"
    assert requests_seen == []
    assert not store.get("llm_local_base_url")


@pytest.mark.asyncio
async def test_status_reports_a_blocked_saved_address_without_a_request(
    lite: None, store: dict[str, Any], requests_seen: list[str]
) -> None:
    store.update(
        {"backend": "ollama", "llm_local_base_url": _META, "llm_local_model": "m"}
    )
    r = await _call("GET", "/api/local-models/status")
    assert r.status_code == 200
    body = r.json()
    assert body["reachable"] is False
    assert body["available"] is False
    assert "metadata" in body["message"]
    assert requests_seen == []


@pytest.mark.asyncio
async def test_backend_refuses_a_name_that_resolves_to_metadata(
    lite: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        ormod,
        "load_user_settings",
        lambda *_a, **_k: {
            "backend": "ollama",
            "llm_local_base_url": f"{_META}:11434",
            "llm_local_model": "m",
        },
    )
    seen: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200)

    settings = SimpleNamespace(
        openrouter=SimpleNamespace(
            api_key="", base_url="", model_default="", model_fallback=""
        ),
        agent=SimpleNamespace(llm=SimpleNamespace(fallback_chain=())),
    )
    backend = ormod.OpenRouterBackend(
        settings,  # type: ignore[arg-type]
        user_id=uuid4(),
        client=httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )
    with pytest.raises(local.BlockedAddressError):
        await backend._auth_header()
    assert seen == []
    await backend.aclose()


@pytest.mark.asyncio
async def test_operator_address_is_used_in_multi_user_mode(
    store: dict[str, Any], requests_seen: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(local.LOCAL_BASE_URL_ENV, "http://localhost:11434")
    store.update({"backend": "ollama", "llm_local_base_url": _META})
    r = await _call("POST", "/api/local-models/test", json={"model": "m"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert requests_seen
    assert all(u.startswith("http://127.0.0.1:11434/") for u in requests_seen)
