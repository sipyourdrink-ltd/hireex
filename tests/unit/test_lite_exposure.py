"""Lite exposure (review round 2): loopback bind, Host allowlist, no remote no-login.

- The documented ``docker run``, ``compose.lite.yml`` and the smoke script
  publish the port on 127.0.0.1 only.
- In single-user mode a request whose ``Host`` is not loopback or listed in
  ``HIREEX_AUTH__ALLOWED_HOSTS`` gets 400: a DNS-rebinding page cannot
  reach the API.
- Remote access (``HIREEX_AUTH__ALLOW_REMOTE``) is an explicit opt-in that
  needs login: the API and the lite entrypoint refuse it together with the
  passwordless single-user mode.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import re

import httpx
import pytest

from api.middleware.host_allowlist import host_name
from core.config import _SETTINGS_CACHE, AuthSettings

_REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def single_user(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("HIREEX_AUTH__LOCAL_SINGLE_USER", "true")
    monkeypatch.setenv("HIREEX_AUTH__COOKIE_SECURE", "false")
    monkeypatch.delenv("HIREEX_AUTH__ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("HIREEX_AUTH__ALLOW_REMOTE", raising=False)
    _SETTINGS_CACHE.clear()
    yield
    _SETTINGS_CACHE.clear()


async def _get(host: str, path: str = "/healthz") -> httpx.Response:
    from api.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        return await c.get(path, headers={"host": host})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host", ["localhost", "localhost:8080", "127.0.0.1:8080", "[::1]:8080", "LOCALHOST"]
)
async def test_loopback_hosts_are_served(single_user: None, host: str) -> None:
    r = await _get(host)
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host", ["evil.example", "evil.example:8080", "127.0.0.1.evil.example", "", "[::2]"]
)
async def test_rebinding_hosts_are_refused(single_user: None, host: str) -> None:
    r = await _get(host, "/setup/status")
    assert r.status_code == 400
    assert r.text == "Invalid host header"


@pytest.mark.asyncio
async def test_operator_listed_host_is_served(
    single_user: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HIREEX_AUTH__ALLOWED_HOSTS", "hireex.lan, Box.Local")
    _SETTINGS_CACHE.clear()
    assert (await _get("hireex.lan:8080")).status_code == 200
    assert (await _get("box.local")).status_code == 200
    assert (await _get("other.lan")).status_code == 400


@pytest.mark.asyncio
async def test_multi_user_mode_checks_hosts_only_when_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HIREEX_AUTH__LOCAL_SINGLE_USER", raising=False)
    monkeypatch.delenv("HIREEX_AUTH__ALLOWED_HOSTS", raising=False)
    _SETTINGS_CACHE.clear()
    try:
        assert (await _get("api.example.com")).status_code == 200
        monkeypatch.setenv("HIREEX_AUTH__ALLOWED_HOSTS", "api.example.com")
        _SETTINGS_CACHE.clear()
        assert (await _get("api.example.com")).status_code == 200
        assert (await _get("evil.example")).status_code == 400
    finally:
        _SETTINGS_CACHE.clear()


def test_host_name_parsing() -> None:
    assert host_name("Example.COM:443") == "example.com"
    assert host_name("[::1]:8080") == "::1"
    assert host_name("[::1]") == "::1"
    assert host_name("127.0.0.1") == "127.0.0.1"


def test_remote_access_refuses_the_no_login_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HIREEX_AUTH__LOCAL_SINGLE_USER", "true")
    monkeypatch.setenv("HIREEX_AUTH__ALLOW_REMOTE", "true")
    monkeypatch.setenv("HIREEX_AUTH__COOKIE_SECURE", "false")
    with pytest.raises(ValueError, match="needs login"):
        AuthSettings().validate_runtime()
    monkeypatch.setenv("HIREEX_AUTH__LOCAL_SINGLE_USER", "false")
    AuthSettings().validate_runtime()  # remote with login: allowed


def test_lite_entrypoint_refuses_remote_without_login() -> None:
    script = (_REPO / "deploy" / "lite" / "entrypoint.sh").read_text(encoding="utf-8")
    block = script[script.index("HIREEX_AUTH__ALLOW_REMOTE") :]
    assert "exit 1" in block.split("esac", 1)[0]
    default = 'HIREEX_AUTH__LOCAL_SINGLE_USER="${HIREEX_AUTH__LOCAL_SINGLE_USER:-true}"'
    assert default in script


def test_every_documented_publish_is_loopback() -> None:
    compose = (_REPO / "compose.lite.yml").read_text(encoding="utf-8")
    docs = (_REPO / "docs" / "lite-mode.md").read_text(encoding="utf-8")
    smoke = (_REPO / "scripts" / "lite_smoke.sh").read_text(encoding="utf-8")
    assert re.search(r'ports: \["127\.0\.0\.1:8080:8080"\]', compose)
    published = re.findall(r"-p\s+\"?([^\s\"]+)", docs + smoke)
    assert published, "no published port found"
    for spec in published:
        assert spec.startswith("127.0.0.1:"), spec
