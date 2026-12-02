"""MT-636 — verify ``_send_gotrue_otp`` forwards the visitor's IP to GoTrue.

Without this, GoTrue's per-IP rate-limit bucket sees only the api
container's docker-network IP, so every visitor shares one 200/h cap.
At ~50 active users the bucket can drain in 30 minutes and 429s every
legitimate magic-link send.

Asserts the ``_gotrue_client_ip`` helper extracts the right IP and
that ``_send_gotrue_otp`` puts it in the outbound ``x-forwarded-for``
header.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from fastapi import Request
import pytest

from api.routes.auth import _gotrue_client_ip

# excluded-pending-rewrite: the email catalogs are removed; these tests run
# the mail paths on the raw-key fallback of ``core.i18n.t``.
pytestmark = pytest.mark.usefixtures("i18n_raw_key_fallback")


def _request_for(
    *,
    headers: dict[str, str] | None = None,
    client: tuple[str, int] | None = ("203.0.113.7", 51234),
) -> Request:
    """Build a minimal FastAPI ``Request`` with the given headers + client."""
    raw_headers = []
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode(), v.encode()))
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "headers": raw_headers,
        "client": client,
    }
    return Request(scope)


def test_picks_first_xff_hop() -> None:
    """``X-Forwarded-For: a, b, c`` → ``a`` (left-most = real client)."""
    req = _request_for(headers={"x-forwarded-for": "1.2.3.4, 10.0.0.1"})
    assert _gotrue_client_ip(req) == "1.2.3.4"


def test_falls_back_to_request_client() -> None:
    """No XFF header → ``request.client.host``."""
    req = _request_for(client=("198.51.100.42", 9000))
    assert _gotrue_client_ip(req) == "198.51.100.42"


def test_returns_none_when_neither_present() -> None:
    """No XFF + no client (e.g. raw ASGI test) → ``None``."""
    req = _request_for(client=None)
    assert _gotrue_client_ip(req) is None


def test_strips_whitespace_in_xff() -> None:
    """A header padded with spaces must still parse the first hop cleanly."""
    req = _request_for(headers={"x-forwarded-for": "   1.2.3.4   ,5.6.7.8"})
    assert _gotrue_client_ip(req) == "1.2.3.4"


@pytest.mark.asyncio
async def test_send_gotrue_otp_includes_xff(monkeypatch: pytest.MonkeyPatch) -> None:
    """The httpx POST to GoTrue ``/otp`` must carry ``x-forwarded-for``."""
    captured_headers: dict[str, str] = {}

    class _StubResponse:
        status_code = 200
        text = ""
        headers: dict[str, str] = {}

    class _StubClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _StubClient:
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

        async def post(
            self, url: str, *, json: Any, headers: dict[str, str]
        ) -> _StubResponse:
            captured_headers.update(headers)
            return _StubResponse()

    # Patch httpx in the auth module — the route imports the symbol
    # directly, so replacing it on ``api.routes.auth`` is the surface.
    import api.routes.auth as auth_module

    monkeypatch.setattr(
        auth_module.httpx,
        "AsyncClient",
        _StubClient,
    )

    req = _request_for(headers={"x-forwarded-for": "203.0.113.99"})

    # Build a minimal Settings object that exposes only the fields the
    # OTP send path reads.
    cfg = SimpleNamespace(
        gotrue_url="http://gotrue:9999",
        gotrue_anon_key="",
    )
    settings = SimpleNamespace(
        auth=cfg,
        web=SimpleNamespace(public_origin="https://app.example.com"),
    )

    await auth_module._send_gotrue_otp(
        settings=settings,  # type: ignore[arg-type]
        email="user1@example.com",
        locale="en",
        subject_key="magic_link_subject",
        body_key="magic_link_body_intro",
        next_path=None,
        request=req,
    )

    assert captured_headers.get("x-forwarded-for") == "203.0.113.99"
    # Locale header still present (parity with pre-MT-636 behaviour).
    assert captured_headers.get("x-hireex-locale") == "en"
