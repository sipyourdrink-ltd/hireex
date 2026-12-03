"""Tests for ``api.routes.auth`` (MT-02 + MT-19 branching).

Mocks GoTrue with ``respx``. Covers:

* ``POST /auth/login`` → 202 ``{"status": "sent"}`` on a 200 from GoTrue,
* ``POST /auth/login`` → 502 when GoTrue returns 5xx,
* ``GET  /auth/callback`` → 303 + ``Set-Cookie: hireex-session=…`` and
  ``Location: /onboarding`` (relative — MT-661),
* ``GET  /auth/callback`` → 401 on GoTrue verify failure,
* per-email rate limiter — 6th call within the hour returns 429.

MT-19 added a DB read to ``/login`` (mode resolver + approved-email
lookup); the fixture below overrides ``get_db`` with a stub that
returns "live" for the mode so the email reaches GoTrue without a real
``app_settings`` table.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
import contextlib
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
import respx

from api.dependencies import get_db
from api.main import _register_auth_error_handlers
from api.middleware.rate_limiter import _reset_email_limiter
from api.routes.auth import router as auth_router
from core.config import Settings, get_settings


class _LiveModeSession:
    """Stub session — mode='live' so login goes straight to GoTrue."""

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
        sql = str(stmt)

        class _R:
            def __init__(self, v: Any = None) -> None:
                self._v = v

            def scalar_one_or_none(self) -> Any:
                return self._v

        if "FROM app_settings" in sql:
            return _R('"live"')
        if "FROM approved_invitations" in sql:
            return _R(None)
        return _R(None)

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


@pytest.fixture
def app() -> FastAPI:
    """Mount the auth router on a clean FastAPI instance with stub settings."""
    test_app = FastAPI()
    # P1-auth: register the auth-error handlers so the limiter's
    # ``AuthRateLimitedError`` and the ``EmailStr`` 422 path produce
    # the documented body shapes the production app emits. Without
    # this the test FastAPI defaults to ``{"detail": "..."}`` and
    # silently mismatches the contract the UI reads.
    _register_auth_error_handlers(test_app)
    test_app.include_router(auth_router)

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test-key"
        s.auth.cookie_secure = False  # localhost-style for the test
        s.auth.cookie_domain = None
        s.auth.cookie_name = "hireex-session"
        s.web.public_origin = "https://app.example.com"
        # MT-19: live mode so the route doesn't try the pending-row path.
        s.admin.mode = "live"
        return s

    async def _db_override() -> AsyncIterator[_LiveModeSession]:
        yield _LiveModeSession()

    test_app.dependency_overrides[get_settings] = _settings_override
    test_app.dependency_overrides[get_db] = _db_override
    return test_app


@pytest.fixture(autouse=True)
def _reset_limiter() -> Iterator[None]:
    """Clear both the in-memory and Redis MT-65 limiter state.

    A live local Redis would otherwise accumulate quota for shared
    test emails (``spammy@example.com``) across runs; flushing
    ``auth:link:*`` keeps tests independent without requiring a fresh
    Redis instance.
    """
    import asyncio as _asyncio

    async def _flush() -> None:
        try:
            from core.cache.redis_helper import (
                cache as _cache,
            )
        except Exception:
            return
        if not _cache.connected:
            try:
                await _cache.connect()
            except Exception:
                return
        if _cache.client is None:
            return
        try:
            keys = await _cache.client.keys("auth:link:*")
            if keys:
                await _cache.client.delete(*keys)
        except Exception:
            pass

    _reset_email_limiter()
    try:
        _asyncio.run(_flush())
    except RuntimeError:
        # Already inside a running loop — best-effort skip.
        pass
    yield
    _reset_email_limiter()
    with contextlib.suppress(RuntimeError):
        _asyncio.run(_flush())


def test_login_sends_magic_link(app: FastAPI) -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/auth/login",
                json={"email": "alice@example.com"},
            )
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "sent"
    assert "locale" in body  # MT-18 added the locale echo


def test_login_502_when_gotrue_fails(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5xx exhausts the retry budget (MT-370) — visitor sees 502."""
    # MT-370: zero out the backoff in tests so the retry loop runs four
    # attempts in < 100 ms instead of 21 s of asyncio.sleep.
    from api.routes import auth as _auth_module

    monkeypatch.setattr(_auth_module, "_GOTRUE_RETRY_BACKOFF_S", (0.0, 0.0, 0.0))
    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(500, json={"error": "boom"}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/auth/login",
                json={"email": "alice@example.com"},
            )
    assert r.status_code == 502
    # P1-auth: friendlier copy. The UI renders this verbatim.
    assert r.json()["detail"] == (
        "We're having trouble sending mail. Try again in a minute."
    )


def test_login_succeeds_with_hebrew_locale_cookie(
    app: FastAPI,
) -> None:
    """MT-370: non-ASCII locale must NOT crash the GoTrue POST.

    Pre-fix: the ``x-hireex-subject`` header carried the localised
    Hebrew subject; httpx encodes header values as ASCII and crashed
    the request build with ``UnicodeEncodeError`` BEFORE GoTrue was
    ever contacted, returning 500 to the visitor. The fix drops that
    header and routes the subject only through the JSON body where
    UTF-8 is the wire encoding.
    """
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        # Header values are ASCII at this point (httpx survived the
        # encode), so we know the bug did not regress.
        return httpx.Response(200, json={})

    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(side_effect=_handler)
        with TestClient(app) as client:
            r = client.post(
                "/auth/login",
                json={"email": "ariel@example.com"},
                headers={"accept-language": "he"},
                cookies={"hireex-locale": "he"},
            )
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "sent"
    # MT-370: NO subject header on the wire, only the locale tag.
    assert "x-hireex-subject" not in captured["headers"]
    # Locale rides along on a header-safe whitelist value.
    assert captured["headers"].get("x-hireex-locale") == "he"


def test_login_falls_back_to_en_on_unknown_locale(
    app: FastAPI,
) -> None:
    """MT-370: unknown / non-ASCII locale → header-safe ``en`` fallback."""
    captured: dict[str, Any] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        return httpx.Response(200, json={})

    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(side_effect=_handler)
        with TestClient(app) as client:
            r = client.post(
                "/auth/login",
                json={"email": "alice@example.com"},
                cookies={"hireex-locale": "klingon"},
            )
    assert r.status_code == 202, r.text
    assert captured["headers"].get("x-hireex-locale") == "en"


def test_login_surfaces_gotrue_429_cooldown(
    app: FastAPI,
) -> None:
    """MT-370: GoTrue per-email cooldown surfaces as 429 (not 502)."""
    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(
                429,
                json={"error": "over_email_send_rate_limit"},
                headers={"retry-after": "36"},
            ),
        )
        with TestClient(app) as client:
            r = client.post(
                "/auth/login",
                json={"email": "ariel@example.com"},
            )
    assert r.status_code == 429, r.text
    # Echo the upstream cooldown so the UI renders an honest countdown.
    assert r.headers.get("retry-after") == "36"
    assert "cooldown" in r.json()["detail"].lower()


def test_login_rate_limit_after_5(app: FastAPI) -> None:
    """Hit the limiter with the same email 6 times — 6th returns 429."""
    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            statuses: list[int] = []
            for _ in range(6):
                r = client.post(
                    "/auth/login",
                    json={"email": "spammy@example.com"},
                )
                statuses.append(r.status_code)
    assert statuses[:5] == [202] * 5
    assert statuses[5] == 429


def test_login_rate_limit_lowercases_email(app: FastAPI) -> None:
    """Mixed-case variations bucket into the same window."""
    variants = [
        "Spammy@example.com",
        "spammy@example.com",
        "SPAMMY@EXAMPLE.COM",
        "SpAmMy@example.COM",
        "spammy@Example.com",
        "spammy@example.COM",
    ]
    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            statuses = [
                client.post("/auth/login", json={"email": e}).status_code
                for e in variants
            ]
    assert statuses[5] == 429, statuses


def _state_pair(client: TestClient, params: dict[str, str]) -> tuple[str, str]:
    """MT-66 + MT-385: round-trip the GET so the POST has a matching pair.

    Returns ``(cookie_value, form_value)`` after asserting the two
    halves agree on the *state* portion. MT-385 packs the cookie as
    ``"<state>.<issued_ms>"`` so the helper compares the cookie's
    state half (everything before the ``.``) to the form value.
    """
    import re as _re

    get_resp = client.get("/auth/callback", params=params)
    assert get_resp.status_code == 200, get_resp.text
    cookie = client.cookies.get("__hx_state") or ""
    assert cookie, "GET must set __hx_state cookie"
    match = _re.search(r'name="state" value="([^"]+)"', get_resp.text)
    assert match is not None, "GET must embed hidden state form field"
    form_value = match.group(1)
    cookie_state = cookie.split(".", 1)[0]
    assert form_value == cookie_state, (
        "Form + cookie must agree on state half (double-submit)"
    )
    return cookie, form_value


def _session_cookie_line(set_cookie: str) -> str:
    """Pick the session ``Set-Cookie`` entry out of a comma-joined header.

    ``TestClient`` joins multiple Set-Cookie values with ``, ``; the
    first entry is the ``__hx_state`` clear emitted by the POST handler
    (Max-Age=0). Tests reading ``Max-Age`` need the actual session
    cookie line, not the clear sentinel.
    """
    for part in set_cookie.split(", "):
        if "hireex-session" in part and "__hx_state" not in part:
            return part
    return set_cookie


def test_callback_sets_cookie_and_redirects(app: FastAPI) -> None:
    captured: dict[str, Any] = {}

    def _verify(request: httpx.Request) -> httpx.Response:
        import json

        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={"access_token": "the.jwt.token", "expires_in": 3600},
        )

    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/verify").mock(side_effect=_verify)
        with TestClient(app) as client:
            params = {"token": "magic-link-token", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    assert r.status_code == 303
    # MT-661: Location is now RELATIVE so a misconfigured
    # ``HIREEX_WEB__PUBLIC_ORIGIN`` cannot leak ``localhost:3000`` into
    # the redirect target. The browser resolves the relative URI
    # against the request origin per RFC 7231 §7.1.2.
    assert r.headers["location"] == "/onboarding"
    # GoTrue v2.151.0 requires {type, token_hash} or {type, token, email};
    # we send the former because the magic-link query carries the hash.
    assert captured["body"] == {
        "type": "magiclink",
        "token_hash": "magic-link-token",
    }
    set_cookie = r.headers.get("set-cookie", "")
    # MT-361/MT-362 (residual MT-62): bare cookie name on http+host-only.
    # The fixture pins cookie_secure=False; the resolver therefore
    # yields the bare ``hireex-session`` so the browser accepts the
    # cookie on a dev http://localhost run.
    assert "hireex-session=the.jwt.token" in set_cookie
    assert "__Host-hireex-session=" not in set_cookie, set_cookie
    assert "HttpOnly" in set_cookie
    # P1-cookie: SameSite=Lax is the canonical setting — Strict would
    # block the magic-link cross-site POST in some clients. The
    # ``cookie_attrs`` helper refuses anything but Lax/Strict and pins
    # Lax by default.
    assert "samesite=lax" in set_cookie.lower(), set_cookie
    # Defence-in-depth — never accept SameSite=None on the auth surface.
    assert "samesite=none" not in set_cookie.lower(), set_cookie


def test_callback_accepts_signup_type(app: FastAPI) -> None:
    """First-time addresses get ``type=signup`` from GoTrue's email link."""
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(
                200,
                json={"access_token": "fresh.jwt", "expires_in": 3600},
            ),
        )
        with TestClient(app) as client:
            params = {"token": "signup-token", "type": "signup"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    assert r.status_code == 303
    assert "hireex-session=fresh.jwt" in r.headers.get("set-cookie", "")


def test_callback_rejects_post_without_state(app: FastAPI) -> None:
    """MT-66: POST without the ``__hx_state`` cookie+form pair is 403.

    Closes the "Mallory phishes Alice with a crafted callback URL"
    vector — without the state cookie set by the GET on Alice's
    browser the POST cannot land Mallory's session on Alice.
    """
    with TestClient(app) as client:
        r = client.post(
            "/auth/callback",
            params={"token": "x", "type": "magiclink"},
            follow_redirects=False,
        )
    assert r.status_code == 403
    # P1-auth: friendlier copy — UI renders this inline on the
    # cookie_invalid card without translating opaque jargon.
    assert r.json()["detail"] == "Try the link from the same browser."


def test_callback_burns_state_cookie_on_state_mismatch(app: FastAPI) -> None:
    """MT-508: every 4xx exit MUST burn the ``__hx_state`` cookie.

    Pre-fix the cookie only got cleared on the success path so a
    captured cookie + form-state pair could be replayed for the full
    600s TTL. The fix wraps the route body in a try/except that
    stamps ``Set-Cookie: __hx_state=; Max-Age=0`` onto every
    HTTPException headers map.
    """
    with TestClient(app) as client:
        r = client.post(
            "/auth/callback",
            params={"token": "x", "type": "magiclink"},
            follow_redirects=False,
        )
    assert r.status_code == 403
    set_cookie = r.headers.get("set-cookie", "")
    assert "__hx_state=" in set_cookie, (
        "MT-508 regression: 4xx response missing __hx_state burn."
    )
    assert "Max-Age=0" in set_cookie or "max-age=0" in set_cookie.lower()


def test_logout_rejects_cross_origin_post(app: FastAPI) -> None:
    """MT-509: a POST with a foreign Origin header must 403.

    Pre-fix any malicious page could embed a hidden form pointing at
    /auth/logout and silently log out every signed-in visitor. The
    SameSite=Lax flag was the only barrier; the fix adds an explicit
    Origin check on the FastAPI side.
    """
    with TestClient(app) as client:
        r = client.post(
            "/auth/logout",
            headers={"origin": "https://evil.example"},
        )
    assert r.status_code == 403, (
        "MT-509 regression: cross-origin POST to /auth/logout "
        "succeeded. CSRF window is open."
    )


def test_logout_accepts_same_origin_post(app: FastAPI) -> None:
    """The legitimate same-origin POST still revokes + clears cookies.

    The test fixture pins ``public_origin = https://app.example.com``; an
    Origin header matching that string passes the MT-509 gate.
    """
    with TestClient(app) as client:
        r = client.post(
            "/auth/logout",
            headers={"origin": "https://app.example.com"},
        )
    assert r.status_code == 204, r.text


def test_logout_no_origin_header_still_works(app: FastAPI) -> None:
    """A same-origin AJAX without an explicit Origin header still works.

    Some old browsers and same-origin fetches without an explicit
    ``credentials: 'include'`` strategy elide the Origin header. The
    SameSite=Lax cookie attribute already blocks the cross-origin
    attack vector in modern browsers; we accept missing-Origin to
    avoid breaking legitimate same-origin clients.
    """
    with TestClient(app) as client:
        r = client.post("/auth/logout")
    assert r.status_code == 204, r.text


def test_callback_get_renders_safe_html(app: FastAPI) -> None:
    """GET serves an idempotent HTML page so email-prefetchers don't burn the token."""
    with TestClient(app) as client:
        r = client.get(
            "/auth/callback",
            params={
                "token": "x",
                "type": "magiclink",
                "redirect_to": "https://app.example.com",
            },
        )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    body = r.text
    # Form pointing back at /auth/callback (POST) with the original
    # params preserved. MT-270: requires a human tap; no auto-submit.
    # MT-66: ``&`` is HTML-escaped to ``&amp;`` in the action attr so
    # a token containing meta characters cannot break out of the value.
    assert 'method="POST"' in body
    assert "/auth/callback?token=x&amp;type=magiclink" in body
    # MT-66: hidden state field + matching cookie set on the same page.
    assert 'name="state"' in body
    assert "__hx_state=" in r.headers.get("set-cookie", "")
    # Cache + robots hardening — keeps the page out of crawl indexes
    # and link-cache rings.
    assert "no-store" in r.headers.get("cache-control", "")
    assert "noindex" in r.headers.get("x-robots-tag", "")


def test_callback_get_has_no_auto_submit_script(app: FastAPI) -> None:
    """MT-270 + MT-385: the GET click-through MUST NOT auto-submit.

    Microsoft 365 SafeLinks, Proofpoint URL Defense, Mimecast URL
    Protect, Bitdefender GZ and Cisco Talos render the destination in
    a JS-enabled sandbox and would fire any inline ``submit()`` call —
    burning the one-shot magic-link token before the human ever taps.

    MT-385 added a *defensive* ``<script>`` (closure-state pattern + a
    pointer-event marker) so a sandbox that scrapes the rendered HTML
    without running our JS sees ``state=""`` on the visible form. The
    inline script does NOT auto-submit — it only populates the state
    field on real pointerdown / mousedown / touchstart / keydown
    events. The assertions below match the actual MT-270 invariant
    (no programmatic form submission) without banning all script
    blocks outright.
    """
    with TestClient(app) as client:
        r = client.get(
            "/auth/callback",
            params={"token": "x", "type": "magiclink"},
        )
    assert r.status_code == 200
    body = r.text.lower()
    # Hard-bans on auto-submission vectors. The MT-385 script only
    # *populates* hidden inputs; it never calls ``form.submit()`` /
    # ``f.submit()`` / ``HTMLFormElement.prototype.submit.call(...)`` /
    # ``new MouseEvent('click')`` etc. We strip JS line-comments
    # before scanning so a documentation comment that mentions
    # ``form.submit()`` (Agent 7's MT-385 anti-scanner notes) does
    # not trip the assertion — only an executable invocation
    # outside ``//`` and ``/* */`` blocks should fail it.
    import re as _re_mt270

    code_only = _re_mt270.sub(r"//[^\n]*", "", body)
    code_only = _re_mt270.sub(
        r"/\*.*?\*/",
        "",
        code_only,
        flags=_re_mt270.DOTALL,
    )
    assert ".submit(" not in code_only, (
        "MT-270: any .submit() invocation auto-burns the token in "
        "JS-rendering email-gateway sandboxes"
    )
    assert 'http-equiv="refresh"' not in body, (
        "MT-270: meta-refresh would also auto-fire the POST"
    )
    # MT-385 closure-state design: the visible JS-path form ships
    # state="" and gets stamped on user pointer events. A sandbox
    # that scrapes the rendered HTML without running JS therefore
    # sees an empty state and 403s downstream.
    assert 'name="state" value=""' in body, (
        "MT-385: visible JS-path form must ship empty state attr"
    )
    # The visible Continue button is the only forward path.
    assert 'type="submit"' in body
    assert ">continue<" in body


def test_callback_rejects_unsupported_type(app: FastAPI) -> None:
    with TestClient(app) as client:
        r = client.post(
            "/auth/callback",
            params={"token": "x", "type": "recovery"},
            follow_redirects=False,
        )
    assert r.status_code == 400
    assert r.json()["detail"] == "Unsupported callback type."


def test_callback_rejects_when_gotrue_says_no(app: FastAPI) -> None:
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(401, json={"error": "expired"}),
        )
        with TestClient(app) as client:
            params = {"token": "stale", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid or expired link."


def test_callback_rejects_when_gotrue_returns_2xx_without_token(app: FastAPI) -> None:
    """Defensive: a malformed 200 from GoTrue should be a 401, not a 500."""
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(200, json={"expires_in": 3600}),
        )
        with TestClient(app) as client:
            params = {"token": "weird", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid or expired link."


def test_callback_cookie_max_age_matches_jwt_exp(app: FastAPI) -> None:
    """MT-60: cookie ``Max-Age`` mirrors the JWT ``exp``, not ``expires_in``.

    GoTrue's ``expires_in`` field tracks refresh-token TTL semantics that
    do not apply to a single-cookie HttpOnly setup. Pinning the cookie
    to ``exp − now`` means bumping ``GOTRUE_JWT_EXP`` no longer requires
    a redeploy of the API to keep users signed in.
    """
    from datetime import UTC, datetime, timedelta
    import time as _time

    from jose import jwt as _jose_jwt

    # The callback trusts ``exp`` only after verifying the token with the
    # shared GoTrue secret (Sonar S5659), so sign with the configured one.
    secret = "test-callback-shared-secret-32-bytes-min"
    base_settings = app.dependency_overrides[get_settings]

    def _settings_with_secret() -> Settings:
        s = base_settings()
        s.auth.jwt_secret = secret
        return s

    app.dependency_overrides[get_settings] = _settings_with_secret

    # 7-day JWT but GoTrue still reports the legacy 3600 expires_in —
    # the cookie must follow the JWT, not the field.
    seven_days = 7 * 24 * 3600
    exp_ts = int((datetime.now(UTC) + timedelta(seconds=seven_days)).timestamp())
    token = _jose_jwt.encode(
        {"sub": "u", "email": "x@y", "aud": "authenticated", "exp": exp_ts},
        secret,
        algorithm="HS256",
    )
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(
                200,
                json={"access_token": token, "expires_in": 3600},
            ),
        )
        with TestClient(app) as client:
            params = {"token": "x", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            t0 = int(_time.time())
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    assert r.status_code == 303
    set_cookie = _session_cookie_line(r.headers.get("set-cookie", ""))
    # Extract Max-Age=<int>
    import re as _re

    m = _re.search(r"Max-Age=(\d+)", set_cookie, _re.IGNORECASE)
    assert m, f"Set-Cookie missing Max-Age: {set_cookie}"
    max_age = int(m.group(1))
    expected_min = exp_ts - t0 - 5  # tolerance for slow CI
    expected_max = exp_ts - t0 + 1
    assert expected_min <= max_age <= expected_max, (
        f"max_age={max_age} not in [{expected_min}, {expected_max}]; "
        f"raw cookie: {set_cookie}"
    )
    # And it must not be the legacy expires_in=3600 leak.
    assert max_age != 3600


def test_callback_drops_host_prefix_on_http_dev(app: FastAPI) -> None:
    """MT-361/MT-362 (residual MT-62): bare cookie name on http+host-only.

    The fixture pins ``cookie_secure=False`` AND ``cookie_domain=None``.
    On a dev ``http://`` request the resolver therefore yields the bare
    ``hireex-session`` name — the ``__Host-`` prefix REQUIRES the
    ``Secure`` attribute or browsers silently drop the cookie, looping
    the user back to /login. The MT-188 prefix path is exercised by
    ``test_callback_uses_host_prefix_when_secure`` below.
    """
    from datetime import UTC, datetime, timedelta

    from jose import jwt as _jose_jwt

    exp_ts = int(
        (datetime.now(UTC) + timedelta(hours=1)).timestamp(),
    )
    token = _jose_jwt.encode(
        {"sub": "u", "email": "x@y", "aud": "authenticated", "exp": exp_ts},
        "irrelevant",
        algorithm="HS256",
    )
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(
                200,
                json={"access_token": token, "expires_in": 3600},
            ),
        )
        with TestClient(app) as client:
            params = {"token": "x", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    set_cookie = _session_cookie_line(r.headers.get("set-cookie", ""))
    assert "hireex-session=" in set_cookie, set_cookie
    assert "__Host-hireex-session=" not in set_cookie, (
        "MT-361/MT-362 (residual MT-62): browsers reject a __Host- "
        "cookie without Secure; on http://localhost the bare name must "
        "be used."
    )
    # The set must NOT carry Secure on dev (the resolver flips it OFF).
    assert "Secure" not in set_cookie, set_cookie
    # P1-cookie: SameSite=Lax is canonical for the magic-link flow.
    assert "samesite=lax" in set_cookie.lower(), set_cookie


def test_callback_uses_host_prefix_when_secure(app: FastAPI) -> None:
    """MT-188: ``__Host-`` prefix retained on real (Secure) deploys.

    Pins ``cookie_secure=True`` + ``cookie_domain=None`` to model the
    host-only HTTPS deploy. The TestClient's base_url is ``https://``
    so ``_resolve_cookie_secure`` keeps the Secure flag on; the
    resolver returns the prefixed name and the cookie carries Secure.
    """
    from datetime import UTC, datetime, timedelta

    from jose import jwt as _jose_jwt

    def _settings_secure() -> Settings:
        s = Settings()
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test-key"
        s.auth.cookie_secure = True
        s.auth.cookie_domain = None
        s.auth.cookie_name = "hireex-session"
        s.web.public_origin = "https://app.example.com"
        s.admin.mode = "live"
        return s

    app.dependency_overrides[get_settings] = _settings_secure

    exp_ts = int(
        (datetime.now(UTC) + timedelta(hours=1)).timestamp(),
    )
    token = _jose_jwt.encode(
        {"sub": "u", "email": "x@y", "aud": "authenticated", "exp": exp_ts},
        "irrelevant",
        algorithm="HS256",
    )
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(
                200,
                json={"access_token": token, "expires_in": 3600},
            ),
        )
        with TestClient(app, base_url="https://api.test") as client:
            params = {"token": "x", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    set_cookie = _session_cookie_line(r.headers.get("set-cookie", ""))
    assert "__Host-hireex-session=" in set_cookie, set_cookie
    assert "Path=/" in set_cookie or "path=/" in set_cookie
    assert "Domain=" not in set_cookie, set_cookie
    assert "Secure" in set_cookie, set_cookie


def test_callback_cookie_max_age_floor_when_jwt_already_expired(
    app: FastAPI,
) -> None:
    """A stale token still issues a usable cookie (>= 60 s floor).

    The kill-switch path inside ``get_current_user`` rejects the token
    on the next request anyway; we only need the browser to retain the
    cookie long enough to make that round trip.
    """
    from datetime import UTC, datetime, timedelta

    from jose import jwt as _jose_jwt

    exp_ts = int((datetime.now(UTC) - timedelta(seconds=10)).timestamp())
    token = _jose_jwt.encode(
        {"sub": "u", "email": "x@y", "aud": "authenticated", "exp": exp_ts},
        "irrelevant",
        algorithm="HS256",
    )
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(
                200,
                json={"access_token": token, "expires_in": 3600},
            ),
        )
        with TestClient(app) as client:
            params = {"token": "x", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    set_cookie = _session_cookie_line(r.headers.get("set-cookie", ""))
    import re as _re

    m = _re.search(r"Max-Age=(\d+)", set_cookie, _re.IGNORECASE)
    assert m, set_cookie
    assert int(m.group(1)) >= 60


# ---------------------------------------------------------------------------
# P1-auth — full failure-mode matrix.
#
# Each test below pins one entry from the documented failure table:
# invalid email format, per-email rate-limit, GoTrue 5xx, DB
# unreachable, magic-link expired/replayed, double-submit failure,
# callback type rejection, concurrent-flow newest-wins. The body
# shape MUST match the contract the UI reads — every key the UI
# expects to render appears in an assertion here, so a future copy
# refresh that drops a field fails at the test boundary instead of
# at customer-support escalation.
# ---------------------------------------------------------------------------


def test_login_invalid_email_returns_friendly_422(app: FastAPI) -> None:
    """Pydantic ``EmailStr`` rejection -> friendly 422 body.

    ``EmailStr`` does the parse; the global validation handler
    flattens the FastAPI default body to the documented friendly copy
    so the magic-link card can render the message inline without
    pattern-matching on FastAPI's nested ``loc/msg/type`` shape.
    """
    with TestClient(app) as client:
        r = client.post(
            "/auth/login",
            json={"email": "not-an-email"},
        )
    assert r.status_code == 422, r.text
    assert r.json() == {"detail": "That doesn't look like an email."}


def test_login_invalid_email_blank_returns_friendly_422(app: FastAPI) -> None:
    """Empty-string email also lands the friendly 422 body."""
    with TestClient(app) as client:
        r = client.post("/auth/login", json={"email": ""})
    assert r.status_code == 422
    assert r.json() == {"detail": "That doesn't look like an email."}


def test_login_rate_limit_body_carries_retry_after(app: FastAPI) -> None:
    """6th /login over 5/h emits 429 with retry_after_s + Retry-After.

    The body is the contract the UI countdown reads; the header is
    the contract every non-XHR client (curl, vanilla fetch retry)
    reads. Both must be present and agree.
    """
    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            for _ in range(5):
                r0 = client.post(
                    "/auth/login",
                    json={"email": "throttle@example.com"},
                )
                assert r0.status_code == 202
            r = client.post(
                "/auth/login",
                json={"email": "throttle@example.com"},
            )
    assert r.status_code == 429
    body = r.json()
    assert body["detail"] == ("Too many magic-link requests; try later.")
    # ``retry_after_s`` must be a positive int — never 0, never None.
    retry = body.get("retry_after_s")
    assert isinstance(retry, int) and retry >= 1, body
    # Header mirrors the body so a vanilla client also sees the hint.
    assert r.headers.get("Retry-After") == str(retry)


def test_login_502_body_is_friendly_copy(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GoTrue 5xx surfaces as a friendly 502 banner copy.

    Already covered by the legacy test for the literal copy; this
    extra one pins the *exact* sentence the UI banner renders so a
    future operator copy refresh can't silently change the contract.
    """
    # MT-370: zero out the retry backoff so the exhaustion path runs in
    # < 100 ms instead of 21 s of asyncio.sleep.
    from api.routes import auth as _auth_module

    monkeypatch.setattr(_auth_module, "_GOTRUE_RETRY_BACKOFF_S", (0.0, 0.0, 0.0))
    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(503, json={"error": "smtp down"}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/auth/login",
                json={"email": "smtp-down@example.com"},
            )
    assert r.status_code == 502
    assert r.json() == {
        "detail": "We're having trouble sending mail. Try again in a minute.",
    }


def test_login_503_when_db_unreachable() -> None:
    """A SQLAlchemy ``OperationalError`` mid-login -> friendly 503.

    Builds a parallel app with a session stub that raises on every
    query so the route's try/except wrapper fires. ``rollback`` and
    ``commit`` are no-ops on the stub so the only path through is the
    503 emit.
    """
    from sqlalchemy.exc import OperationalError as _OpError

    class _DbDownSession:
        async def execute(self, *_a: Any, **_kw: Any) -> Any:
            raise _OpError("SELECT 1", {}, Exception("connection refused"))

        async def commit(self) -> None:
            pass

        async def rollback(self) -> None:
            pass

        async def close(self) -> None:
            pass

    test_app = FastAPI()
    _register_auth_error_handlers(test_app)
    test_app.include_router(auth_router)

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.cookie_secure = False
        s.auth.cookie_domain = None
        s.web.public_origin = "https://app.example.com"
        s.admin.mode = "live"
        return s

    async def _db_override() -> AsyncIterator[_DbDownSession]:
        yield _DbDownSession()

    test_app.dependency_overrides[get_settings] = _settings_override
    test_app.dependency_overrides[get_db] = _db_override

    with TestClient(test_app) as client:
        r = client.post(
            "/auth/login",
            json={"email": "user@example.com"},
        )
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": "Service warming up — try again."}


def test_callback_link_expired_friendly_401(app: FastAPI) -> None:
    """GoTrue 401 (expired hash) -> 401 ``Invalid or expired link.``."""
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(
                401,
                json={"error": "Token has expired or is invalid"},
            ),
        )
        with TestClient(app) as client:
            params = {"token": "expired-hash", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    assert r.status_code == 401
    assert r.json() == {"detail": "Invalid or expired link."}


def test_callback_link_replayed_friendly_401(app: FastAPI) -> None:
    """A second consume of the same token gets the same 401 body.

    GoTrue invalidates the hash on the first ``/verify``; a replay
    therefore lands the same upstream 401. The UI redirects to
    ``/login?error=link_expired`` regardless of cause — so the body
    contract is identical to the expired case.
    """
    with respx.mock() as mock:
        # First call: success. Second call: 401 (token already used).
        responses = [
            httpx.Response(
                200,
                json={"access_token": "tok", "expires_in": 3600},
            ),
            httpx.Response(
                401,
                json={"error": "Token has expired or is invalid"},
            ),
        ]
        mock.post("http://gotrue.test/verify").mock(side_effect=responses)
        with TestClient(app) as client:
            params = {"token": "magic-replay", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            ok = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
            assert ok.status_code == 303
            # Second tap on the same link in the inbox: re-arm the
            # state cookie via a fresh GET, then POST. The replay
            # shows up as a backend 401.
            _, form_state2 = _state_pair(client, params)
            replayed = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state2},
                follow_redirects=False,
            )
    assert replayed.status_code == 401
    assert replayed.json() == {"detail": "Invalid or expired link."}


def test_callback_concurrent_newest_wins(app: FastAPI) -> None:
    """Two pending tabs => latest token verifies, older one 401s.

    Mirrors the existing GoTrue ``/otp`` semantic: each magic-link
    send rotates the stored hash, so the older email link's token is
    no longer in GoTrue's table when the user clicks it. We model
    that by wiring the first ``/verify`` to 401 (older hash) and the
    second to 200 (newer hash). The UI surfaces the older-link 401
    using the same friendly copy as expired/replayed.
    """
    with respx.mock() as mock:
        responses = [
            httpx.Response(
                401,
                json={"error": "Token has expired or is invalid"},
            ),
            httpx.Response(
                200,
                json={"access_token": "newer-jwt", "expires_in": 3600},
            ),
        ]
        mock.post("http://gotrue.test/verify").mock(side_effect=responses)
        with TestClient(app) as client:
            params_old = {"token": "older-hash", "type": "magiclink"}
            _, form_old = _state_pair(client, params_old)
            r_old = client.post(
                "/auth/callback",
                params=params_old,
                data={"state": form_old},
                follow_redirects=False,
            )
            params_new = {"token": "newer-hash", "type": "magiclink"}
            _, form_new = _state_pair(client, params_new)
            r_new = client.post(
                "/auth/callback",
                params=params_new,
                data={"state": form_new},
                follow_redirects=False,
            )
    assert r_old.status_code == 401, r_old.text
    assert r_old.json() == {"detail": "Invalid or expired link."}
    assert r_new.status_code == 303, r_new.text
    assert "hireex-session=newer-jwt" in r_new.headers.get("set-cookie", "")


def test_callback_state_missing_friendly_403(app: FastAPI) -> None:
    """Direct POST without state -> 403 with the friendly copy."""
    with TestClient(app) as client:
        r = client.post(
            "/auth/callback",
            params={"token": "x", "type": "magiclink"},
            follow_redirects=False,
        )
    assert r.status_code == 403
    assert r.json() == {
        "detail": "Try the link from the same browser.",
    }


def test_callback_state_mismatch_friendly_403(app: FastAPI) -> None:
    """A POST with the wrong state form value also lands the 403 copy."""
    with TestClient(app) as client:
        params = {"token": "x", "type": "magiclink"}
        _state_pair(client, params)  # arms the cookie
        r = client.post(
            "/auth/callback",
            params=params,
            data={"state": "wrong-state"},
            follow_redirects=False,
        )
    assert r.status_code == 403
    assert r.json() == {
        "detail": "Try the link from the same browser.",
    }


def test_callback_unsupported_type_returns_friendly_400(app: FastAPI) -> None:
    """``type=recovery`` (out-of-scope) -> 400 + friendly copy.

    Magic-link / signup are the two we handle. Anything else (including
    GoTrue's ``recovery`` / ``invite`` / ``email_change``) falls
    through with a deterministic 400 — the UI lands the user back on
    /login with a generic error rather than guessing what the link
    meant.
    """
    with TestClient(app) as client:
        r = client.post(
            "/auth/callback",
            params={"token": "x", "type": "recovery"},
            follow_redirects=False,
        )
    assert r.status_code == 400
    assert r.json() == {"detail": "Unsupported callback type."}


# ---------------------------------------------------------------------------
# MT-385 follow-up (2026-04-27 P0) — anti-prefetch gate false-positive
# audit. Pre-fix the gate stranded real users behind the "We couldn't
# finish that" copy because:
#   * L3 dwell threshold of 600 ms tripped fast-tap users (Apple touch,
#     Gmail mobile inline-browser, desktop double-tap-Enter).
#   * L2 keydown listener accepted only ``Enter`` / ``Space`` so a
#     screen-reader synthesised activation left ``intk`` empty.
#   * L5 UA fingerprint widening was only documented as no-JS scoped;
#     the test matrix below pins the contract.
# Each test below stamps either a real-human submission (loose timing,
# pointer event marker, plausible UA) or a scanner submission (sub-
# threshold dwell, no pointer event, scanner UA) and asserts the
# documented status code. The parametrised matrix runs the same
# assertions across five known-human UAs and five known-scanner UAs.
# ---------------------------------------------------------------------------


_HUMAN_UAS: tuple[str, ...] = (
    # Desktop Chrome 120 on macOS.
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    # iOS Safari (iPhone 15 Pro).
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 "
    "Mobile/15E148 Safari/604.1",
    # Gmail in-app WebView on Android.
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36 "
    "GSA/15.5.30.29.arm64",
    # Edge mobile on iOS.
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 EdgiOS/120.0",
    # Firefox 121 on Linux.
    "Mozilla/5.0 (X11; Linux x86_64; rv:121.0) Gecko/20100101 Firefox/121.0",
)

_SCANNER_UAS: tuple[str, ...] = (
    # Microsoft 365 SafeLinks pre-fetcher.
    "Mozilla/5.0 (compatible; SafeLinks; +https://safelinks.protection.outlook.com)",
    # Proofpoint URL Defense.
    "Mozilla/5.0 (compatible; ProofpointURLDefense/2.0; urldefense@proofpoint.com)",
    # Mimecast URL Protect.
    "Mozilla/5.0 (compatible; Mimecast URL Protection)",
    # Bitdefender GravityZone link scanner.
    "Mozilla/5.0 (compatible; Bitdefender GravityZone URL Scanner)",
    # Naked HeadlessChrome (Puppeteer / Playwright).
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) HeadlessChrome/121.0.6167.85 Safari/537.36",
)


def _arm_state_with_dwell(
    client: TestClient,
    params: dict[str, str],
    dwell_ms: int,
) -> tuple[str, str]:
    """Round-trip the GET, then back-date the cookie by ``dwell_ms``.

    Args:
        client: TestClient to drive the round-trip.
        params: Query params for the GET (token + type + redirect_to).
        dwell_ms: Number of milliseconds to subtract from the cookie's
            ``issued_ms`` half so the POST sees ``now - issued_ms ==
            dwell_ms``. Used to simulate a slow human (>200 ms) or a
            fast scanner (<100 ms) without ``time.sleep``.

    Returns:
        Tuple ``(cookie_value, form_state)``. The cookie is
        ``"<state>.<back-dated-issued_ms>"``; the form state is the
        ``state`` half so the double-submit check still passes. The
        helper writes the back-dated cookie back into ``client.cookies``
        so the next POST ships it.
    """
    import time as _t

    cookie, form_state = _state_pair(client, params)
    state_part = cookie.split(".", 1)[0]
    back_dated_ms = int(_t.time() * 1000) - dwell_ms
    rewritten = f"{state_part}.{back_dated_ms}"
    client.cookies.set("__hx_state", rewritten, path="/auth/callback")
    return rewritten, form_state


def _gotrue_ok(token: str = "the.jwt.token") -> httpx.Response:
    """Convenience: 200 from GoTrue with a usable access token."""
    return httpx.Response(
        200,
        json={"access_token": token, "expires_in": 3600},
    )


def test_mt385_real_human_passes_all_layers(app: FastAPI) -> None:
    """A 700 ms dwell + intk stamped + Gmail Mobile UA must succeed.

    Pre-fix the 600 ms threshold stranded fast-tap users. The follow-up
    drops the floor to 200 ms; this test pins a comfortably-above
    threshold (700 ms) plus a real human UA and asserts the 303 Found
    redirect lands. Acts as the canonical 'real human' regression
    guard for the JS-path defences.
    """
    human_ua = _HUMAN_UAS[2]  # Gmail in-app WebView on Android
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=_gotrue_ok(),
        )
        with TestClient(app) as client:
            params = {"token": "human-tap", "type": "magiclink"}
            _, form_state = _arm_state_with_dwell(client, params, 700)
            r = client.post(
                "/auth/callback",
                params=params,
                data={
                    "state": form_state,
                    "intk": form_state,  # L2: pointer-event stamp
                    "vja": "1",  # L3: JS-path marker
                },
                headers={"user-agent": human_ua},
                follow_redirects=False,
            )
    assert r.status_code == 303, (
        f"MT-385: real human (dwell=700ms, intk stamped, Gmail UA) "
        f"must pass; got {r.status_code} {r.text!r}"
    )
    assert "hireex-session=" in r.headers.get("set-cookie", "")


def test_mt385_scanner_no_pointer_no_dwell_blocked(app: FastAPI) -> None:
    """50 ms dwell + empty intk + Outlook scanner UA must 403.

    Models a plausible enterprise URL scanner: it scrapes the rendered
    HTML and POSTs the visible form within 50 ms with empty hidden
    fields. The double-submit check (L4) actually catches the empty
    state field first — but the assertion just pins that the request
    is blocked, not which gate fired.
    """
    scanner_ua = "MS Outlook URL Scanner / SafeLinks pre-fetch"
    with TestClient(app) as client:
        params = {"token": "scanner-fetch", "type": "magiclink"}
        _arm_state_with_dwell(client, params, 50)  # arms the cookie
        # Scanner ships empty form fields (rendered HTML had state="").
        r = client.post(
            "/auth/callback",
            params=params,
            data={"state": "", "intk": "", "vja": "1"},
            headers={"user-agent": scanner_ua},
            follow_redirects=False,
        )
    assert r.status_code == 403, (
        f"MT-385: scanner (dwell=50ms, no intk, Outlook UA) must 403; "
        f"got {r.status_code} {r.text!r}"
    )


def test_mt385_l3_loosened_threshold_admits_fast_human(app: FastAPI) -> None:
    """A 250 ms dwell (above 200 ms floor) on the JS path passes L3.

    Pre-fix the 600 ms threshold rejected this exact shape. The follow-
    up loosens the JS floor to 200 ms; a 250 ms dwell is above the new
    threshold and below the old, so a regression that bumps the floor
    back up will fail this test.
    """
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=_gotrue_ok(),
        )
        with TestClient(app) as client:
            params = {"token": "fast-human", "type": "magiclink"}
            _, form_state = _arm_state_with_dwell(client, params, 250)
            r = client.post(
                "/auth/callback",
                params=params,
                data={
                    "state": form_state,
                    "intk": form_state,
                    "vja": "1",
                },
                headers={"user-agent": _HUMAN_UAS[1]},  # iOS Safari
                follow_redirects=False,
            )
    assert r.status_code == 303, (
        "MT-385 follow-up: 250 ms dwell on the JS path must pass the "
        "L3 floor (200 ms). A regression that bumps the floor would "
        "re-strand fast-tap users."
    )


def test_mt385_l3_blocks_sub_floor_dwell(app: FastAPI) -> None:
    """A 50 ms dwell on the JS path is below the floor → 403.

    Closes the lower bound: the 200 ms floor still catches the median
    enterprise sandbox click time (30-150 ms). Without this assertion
    a future relaxation could collapse the timing gate into a no-op.
    """
    with TestClient(app) as client:
        params = {"token": "robot-fast", "type": "magiclink"}
        _, form_state = _arm_state_with_dwell(client, params, 50)
        r = client.post(
            "/auth/callback",
            params=params,
            data={
                "state": form_state,
                "intk": form_state,
                "vja": "1",
            },
            headers={"user-agent": _HUMAN_UAS[0]},  # vanilla Chrome
            follow_redirects=False,
        )
    assert r.status_code == 403, (
        "MT-385: 50 ms dwell on the JS path must trip L3 even with a "
        "vanilla UA — the timing gate is the load-bearing defence."
    )


def test_mt385_l2_no_pointer_marker_blocked(app: FastAPI) -> None:
    """JS path with state populated but intk empty → L2 trips.

    Models a sandbox that scraped the closure-state via JS execution
    (so ``state`` arrives populated and ``vja=1``) but never dispatched
    a real pointer event (so ``intk`` stays empty). L2 catches this.
    """
    with TestClient(app) as client:
        params = {"token": "no-pointer", "type": "magiclink"}
        _, form_state = _arm_state_with_dwell(client, params, 800)
        r = client.post(
            "/auth/callback",
            params=params,
            data={"state": form_state, "intk": "", "vja": "1"},
            headers={"user-agent": _HUMAN_UAS[0]},
            follow_redirects=False,
        )
    assert r.status_code == 403, (
        "MT-385 L2: JS path with empty intk must 403 — the absence of "
        "pointerdown/click/keydown is the scanner signature."
    )


def test_mt385_no_js_scanner_ua_engages_dwell_gate(app: FastAPI) -> None:
    """No-JS path + scanner UA + 100 ms dwell → 403 via L5 widening.

    A no-JS visitor (vja absent) with a scanner UA has the timing gate
    widened in by L5; a 100 ms dwell is below the 1500 ms no-JS floor
    so the request 403s. Pins the documented L5 contract: UA-fingerprint
    only kicks in on the no-JS fallback path.
    """
    with TestClient(app) as client:
        params = {"token": "talos", "type": "magiclink"}
        _, form_state = _arm_state_with_dwell(client, params, 100)
        r = client.post(
            "/auth/callback",
            params=params,
            data={"state": form_state},  # no intk, no vja → no-JS path
            headers={"user-agent": "TalosBot/1.0 cisco talos email"},
            follow_redirects=False,
        )
    assert r.status_code == 403, (
        "MT-385 L5: no-JS scanner UA with sub-threshold dwell must "
        "403 — UA fingerprint widens the timing gate onto the no-JS "
        "fallback path."
    )


def test_mt385_no_js_human_with_vanilla_ua_passes(app: FastAPI) -> None:
    """No-JS path + vanilla UA → no timing gate, double-submit alone.

    A user with JavaScript disabled (a11y, Lynx, NoScript, w3m) on a
    vanilla browser UA hits the ``<noscript>`` fallback form. The
    state field is pre-filled server-side so the double-submit check
    still passes; with no scanner UA, the timing gate stays disengaged
    and the user finishes the flow.
    """
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=_gotrue_ok(),
        )
        with TestClient(app) as client:
            params = {"token": "no-js-human", "type": "magiclink"}
            # Even with a 30 ms dwell, the no-JS vanilla-UA path is
            # not gated by L3/L5 — only L1 + L4 carry the load here.
            _, form_state = _arm_state_with_dwell(client, params, 30)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},  # noscript form: no intk, no vja
                headers={"user-agent": "Lynx/2.9.0dev.10 libwww-FM/2.14"},
                follow_redirects=False,
            )
    assert r.status_code == 303, (
        "MT-385: a no-JS user on a vanilla UA must NOT trip the "
        "timing gate — L3/L5 are scoped to JS-path or scanner-UA."
    )


@pytest.mark.parametrize("human_ua", _HUMAN_UAS)
def test_mt385_human_ua_matrix_passes(app: FastAPI, human_ua: str) -> None:
    """Five known-human UAs all clear the JS-path defences.

    Pin the matrix so a future UA-fingerprint widening that
    accidentally catches Edge mobile / Gmail WebView / iOS Safari /
    desktop Chrome / Firefox fails fast at the test boundary.
    """
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=_gotrue_ok(),
        )
        with TestClient(app) as client:
            params = {"token": "human", "type": "magiclink"}
            _, form_state = _arm_state_with_dwell(client, params, 500)
            r = client.post(
                "/auth/callback",
                params=params,
                data={
                    "state": form_state,
                    "intk": form_state,
                    "vja": "1",
                },
                headers={"user-agent": human_ua},
                follow_redirects=False,
            )
    assert r.status_code == 303, (
        f"MT-385: human UA {human_ua!r} must pass the JS-path gate; "
        f"got {r.status_code}."
    )


@pytest.mark.parametrize("scanner_ua", _SCANNER_UAS)
def test_mt385_scanner_ua_matrix_blocked(
    app: FastAPI,
    scanner_ua: str,
) -> None:
    """Five known-scanner UAs all 403 on a sub-threshold no-JS POST.

    Models the documented scanner pattern: no JS execution (so no
    ``vja`` / ``intk``), 80 ms dwell (well below the no-JS 1500 ms
    floor), recognised UA. The L5 widening engages the timing gate
    and the request 403s. A regression that drops a UA from the
    fingerprint list will surface here.
    """
    with TestClient(app) as client:
        params = {"token": "scanner", "type": "magiclink"}
        _, form_state = _arm_state_with_dwell(client, params, 80)
        r = client.post(
            "/auth/callback",
            params=params,
            data={"state": form_state},  # noscript shape, scanner-fast
            headers={"user-agent": scanner_ua},
            follow_redirects=False,
        )
    assert r.status_code == 403, (
        f"MT-385 L5: scanner UA {scanner_ua!r} must trip the timing "
        f"gate on the no-JS path; got {r.status_code}."
    )


def test_mt385_layer_passed_logged_on_success(
    app: FastAPI,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each cleared layer emits ``auth.callback.layer_passed name=…``.

    The follow-up adds structured per-layer trace lines so an operator
    can compute the per-layer false-positive rate post-deploy. This
    test pins that L1, L2, L3, L4 all surface a ``layer_passed`` line
    on a real-human round-trip.
    """
    import logging as _logging

    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=_gotrue_ok(),
        )
        with TestClient(app) as client:
            params = {"token": "trace-ok", "type": "magiclink"}
            _, form_state = _arm_state_with_dwell(client, params, 500)
            with caplog.at_level(
                _logging.INFO,
                logger="api.routes.auth",
            ):
                r = client.post(
                    "/auth/callback",
                    params=params,
                    data={
                        "state": form_state,
                        "intk": form_state,
                        "vja": "1",
                    },
                    headers={"user-agent": _HUMAN_UAS[0]},
                    follow_redirects=False,
                )
    assert r.status_code == 303
    passed = [
        rec.getMessage()
        for rec in caplog.records
        if "auth.callback.layer_passed" in rec.getMessage()
    ]
    # All four JS-path defences must surface a layer_passed line.
    for layer in ("L1", "L2", "L3", "L4"):
        assert any(f"name={layer} " in m for m in passed), (
            f"MT-385: layer_passed name={layer} not emitted on a "
            f"successful round-trip. Records: {passed!r}"
        )


def test_mt385_layer_failed_logged_with_dwell_on_l3_trip(
    app: FastAPI,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A sub-threshold POST emits ``layer_failed name=L3`` with dwell_ms.

    Pins the diagnostic contract: an L3 trip surfaces a structured line
    that includes ``dwell_ms=…`` and ``threshold_ms=…`` so an operator
    can grep prod for the false-positive distribution.
    """
    import logging as _logging

    with TestClient(app) as client:
        params = {"token": "trace-fail", "type": "magiclink"}
        _, form_state = _arm_state_with_dwell(client, params, 50)
        with caplog.at_level(
            _logging.WARNING,
            logger="api.routes.auth",
        ):
            r = client.post(
                "/auth/callback",
                params=params,
                data={
                    "state": form_state,
                    "intk": form_state,
                    "vja": "1",
                },
                headers={"user-agent": _HUMAN_UAS[0]},
                follow_redirects=False,
            )
    assert r.status_code == 403
    failed = [
        rec.getMessage()
        for rec in caplog.records
        if "auth.callback.layer_failed" in rec.getMessage()
    ]
    assert any(
        "name=L3 " in m and "dwell_ms=" in m and "threshold_ms=" in m for m in failed
    ), (
        f"MT-385: layer_failed L3 must include dwell_ms + threshold_ms "
        f"so the false-positive distribution is visible. Records: "
        f"{failed!r}"
    )
