"""End-to-end magic-link auth flow — happy path + every documented failure.

P1-auth: this suite is the contract pact between the FastAPI auth
surface and the ``web/src/app/[locale]/(auth)/login`` UI. The
production app exposes ``/auth/login`` and ``/auth/callback``; the UI
issues real ``fetch`` calls with ``credentials: 'include'`` and
renders inline copy keyed off the response body. The tests below
drive the entire round-trip in-process (no real GoTrue, no real
Postgres) but every assertion is on the *wire shape* the browser
sees — body keys, status code, ``Retry-After`` header — so a future
refactor that silently changes the contract trips a test before it
ships.

Why pytest + ``httpx``/respx instead of a browser driver:

* The Python side ships no browser harness for our own UI; standing
  up a full Next.js dev server inside CI to assert response shapes
  adds 30 s of fixture setup for zero coverage gain over an
  in-process driver.
* Every assertion in the spec ("UI shows the message inline", "UI
  shows banner", "UI redirects to /login?error=link_expired") boils
  down to "the backend response body matches the documented contract"
  — the UI side is a deterministic mapping of body -> JSX which is
  unit-tested separately.
* Per the operator spec: "or pytest+requests if no browser harness
  is wired" — there are no browser fixtures or page-object classes,
  so pytest+httpx is the supported lane today.

The DO-NOT-TOUCH list (cookie attrs, Continue gate, Resend send path)
is honoured: every test below mocks GoTrue at the HTTP layer with
``respx`` and reads the response shape only — none of them assert on
cookie attributes, the URL flow, or the email-send pipeline.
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

# excluded-pending-rewrite: the email catalogs are removed; these tests run
# the mail paths on the raw-key fallback of ``core.i18n.t``.
pytestmark = pytest.mark.usefixtures("i18n_raw_key_fallback")

# --------------------------------------------------------------------------- #
# Override the ``tests/e2e/conftest.py`` autouse fixtures so this auth-only
# suite does not pay the per-session Postgres + agent-respx-router tax. The
# agent e2e harness provisions ``hireex_e2e_<uuid8>`` and a fakeredis client
# for every test under ``tests/e2e/`` — neither is needed for the auth surface
# because we mock GoTrue at the HTTP boundary and stub the DB session
# directly via ``get_db`` overrides. Redefining the same fixture names at the
# module level shadows the conftest version inside this file.
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def _override_prod_get_session() -> None:
    """No-op replacement for the agent suite's DB-binding fixture."""
    return


@pytest.fixture(autouse=True)
def respx_router() -> Iterator[None]:
    """No-op replacement for the agent suite's global respx router.

    Each test below opens its own ``respx.mock()`` block so the routes
    it cares about are deterministic, and an unmocked GoTrue hit fails
    loudly instead of getting silently swallowed by the agent suite's
    catch-all 404 fall-through.
    """
    return None


@pytest.fixture(autouse=True)
def fake_redis() -> None:
    """No-op replacement; the email rate-limit test prefers in-memory state."""
    return


@pytest.fixture(autouse=True)
def neutralize_user_settings() -> None:
    """No-op replacement; the auth route never imports user_settings.json."""
    return


@pytest.fixture
def chain_override() -> Any:
    """Stub for the OpenRouter response override consumed by the agent suite."""
    return None


class _LiveModeSession:
    """Stub ``AsyncSession`` — emulates ``mode='live'`` so login goes to GoTrue."""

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

    async def rollback(self) -> None:
        pass

    async def close(self) -> None:
        pass


def _settings_override() -> Settings:
    """Return a :class:`Settings` instance pinned to the test environment."""
    s = Settings()
    s.auth.gotrue_url = "http://gotrue.test"
    s.auth.gotrue_anon_key = "anon-test-key"
    s.auth.cookie_secure = False
    s.auth.cookie_domain = None
    s.auth.cookie_name = "hireex-session"
    s.web.public_origin = "https://app.example.com"
    s.admin.mode = "live"
    return s


@pytest.fixture
def app() -> FastAPI:
    """Mount the auth router with the production error-shape handlers."""
    test_app = FastAPI()
    _register_auth_error_handlers(test_app)
    test_app.include_router(auth_router)

    async def _db_override() -> AsyncIterator[_LiveModeSession]:
        yield _LiveModeSession()

    test_app.dependency_overrides[get_settings] = _settings_override
    test_app.dependency_overrides[get_db] = _db_override
    return test_app


@pytest.fixture(autouse=True)
def _reset_limiter() -> Iterator[None]:
    """Clear the email + IP limiter state between tests."""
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
            keys += await _cache.client.keys("auth:login:ip:*")
            if keys:
                await _cache.client.delete(*keys)
        except Exception:
            pass

    _reset_email_limiter()
    with contextlib.suppress(RuntimeError):
        _asyncio.run(_flush())
    yield
    _reset_email_limiter()
    with contextlib.suppress(RuntimeError):
        _asyncio.run(_flush())


def _arm_state(client: TestClient, params: dict[str, str]) -> str:
    """Round-trip the GET to set ``__hx_state`` and return the form value."""
    import re as _re

    get_resp = client.get("/auth/callback", params=params)
    assert get_resp.status_code == 200, get_resp.text
    match = _re.search(r'name="state" value="([^"]+)"', get_resp.text)
    assert match is not None, "GET callback missing state field"
    return match.group(1)


# --------------------------------------------------------------------------- #
# Happy path.
# --------------------------------------------------------------------------- #


def test_e2e_happy_path(app: FastAPI) -> None:
    """Full round-trip: login -> 202, callback -> 303 + session cookie.

    This is the only assertion the UI happy path needs to pass:
    POST /auth/login with a valid email accepts the request (202 with
    ``status: "sent"``) and the subsequent /auth/callback POST issues
    the session cookie + the 303 redirect that lands the user on
    /onboarding (or the validated ``next`` deep-link).
    """
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(
                200,
                json={"access_token": "the.jwt.token", "expires_in": 3600},
            ),
        )
        with TestClient(app) as client:
            # Step 1: send magic link.
            login_resp = client.post(
                "/auth/login",
                json={"email": "alice@example.com"},
            )
            assert login_resp.status_code == 202, login_resp.text
            body = login_resp.json()
            assert body["status"] == "sent"
            assert "locale" in body

            # Step 2: simulate the email-link click on /auth/callback.
            params = {"token": "magic-link-token", "type": "magiclink"}
            form_state = _arm_state(client, params)
            cb_resp = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    assert cb_resp.status_code == 303, cb_resp.text
    assert cb_resp.headers["location"].endswith("/onboarding")


# --------------------------------------------------------------------------- #
# Failure modes — body shape contract.
# --------------------------------------------------------------------------- #


def test_e2e_invalid_email_format(app: FastAPI) -> None:
    """Invalid email -> 422 ``{"detail": "That doesn't look like an email."}``.

    UI behaviour: the magic-link card renders the message inline.
    """
    with TestClient(app) as client:
        r = client.post("/auth/login", json={"email": "definitely-not-email"})
    assert r.status_code == 422
    assert r.json() == {"detail": "That doesn't look like an email."}


def test_e2e_email_rate_limited(app: FastAPI) -> None:
    """6th /login per email per hour -> 429 with ``retry_after_s``.

    UI behaviour: the form shows a countdown derived from
    ``retry_after_s``; the spec wording uses minutes — assertion is on
    the wire shape (seconds), the UI converts.
    """
    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            for _ in range(5):
                ok = client.post(
                    "/auth/login",
                    json={"email": "spam-target@example.com"},
                )
                assert ok.status_code == 202
            r = client.post(
                "/auth/login",
                json={"email": "spam-target@example.com"},
            )
    assert r.status_code == 429
    body = r.json()
    assert body["detail"] == "Too many magic-link requests; try later."
    assert isinstance(body["retry_after_s"], int)
    assert body["retry_after_s"] >= 1
    # Header parity for non-XHR clients.
    assert r.headers.get("Retry-After") == str(body["retry_after_s"])


def test_e2e_gotrue_5xx_friendly_502(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GoTrue 5xx -> 502 with the friendly banner copy.

    UI behaviour: the magic-link card surfaces the ``detail`` as a
    banner. The spec uses *exactly* the documented sentence so a
    future refactor must update both the constant and this test.

    MT-370 in the production route does up to three retries over 21 s
    of backoff before giving up; tests neutralise the sleep so the
    suite stays fast — the retry behaviour itself is exercised in
    ``tests/integration/test_auth_routes.py``.
    """
    from api.routes import auth as _auth_module

    if hasattr(_auth_module, "_GOTRUE_RETRY_BACKOFF_S"):
        monkeypatch.setattr(
            _auth_module,
            "_GOTRUE_RETRY_BACKOFF_S",
            (0.0, 0.0, 0.0),
        )
    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(503, json={"error": "smtp down"}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/auth/login",
                json={"email": "user@example.com"},
            )
    assert r.status_code == 502
    assert r.json() == {
        "detail": "We're having trouble sending mail. Try again in a minute.",
    }


def test_e2e_db_unreachable_friendly_503() -> None:
    """``app_settings`` query raises -> 503 with the warming-up copy.

    Builds a parallel app whose session stub raises ``OperationalError``
    on every ``execute`` so the route's try/except wrapper fires.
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


def test_e2e_callback_link_expired(app: FastAPI) -> None:
    """GoTrue 401 (token-hash invalid/expired) -> 401 + friendly copy.

    UI behaviour: redirect to ``/login?error=link_expired`` and render
    the localised ``error_link_expired`` copy; the body assertion is on
    the *backend* response — the redirect logic is in the Next route
    handler ``web/src/app/[locale]/(auth)/auth/callback/route.ts``.
    """
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(
                401,
                json={"error": "Token has expired or is invalid"},
            ),
        )
        with TestClient(app) as client:
            params = {"token": "stale", "type": "magiclink"}
            form_state = _arm_state(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    assert r.status_code == 401
    assert r.json() == {"detail": "Invalid or expired link."}


def test_e2e_callback_link_replayed(app: FastAPI) -> None:
    """A second consume on the same link -> 401, same body shape.

    GoTrue invalidates the hash on the first ``/verify``; subsequent
    POSTs with the same token-hash get 401. The contract is identical
    to the expired case so the UI lands the same friendly copy.
    """
    with respx.mock() as mock:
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
            form_state = _arm_state(client, params)
            ok = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
            assert ok.status_code == 303
            form_state_b = _arm_state(client, params)
            replayed = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state_b},
                follow_redirects=False,
            )
    assert replayed.status_code == 401
    assert replayed.json() == {"detail": "Invalid or expired link."}


def test_e2e_callback_state_missing(app: FastAPI) -> None:
    """POST without the state cookie+form pair -> 403 + friendly copy.

    The spec describes the trigger as "double-submit failure (state
    cookie missing)" — i.e. a curl-style direct POST or a third-party
    origin without the ``__hx_state`` cookie.
    """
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


def test_e2e_callback_concurrent_flows(app: FastAPI) -> None:
    """Two pending magic-links from the same address: newest wins.

    GoTrue's storage rotates the hash on every send so the older
    email-link's token is unknown when clicked. The UI surfaces the
    older 401 with the same friendly copy as expired/replayed.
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
            old = {"token": "older-hash", "type": "magiclink"}
            form_old = _arm_state(client, old)
            r_old = client.post(
                "/auth/callback",
                params=old,
                data={"state": form_old},
                follow_redirects=False,
            )
            new = {"token": "newer-hash", "type": "magiclink"}
            form_new = _arm_state(client, new)
            r_new = client.post(
                "/auth/callback",
                params=new,
                data={"state": form_new},
                follow_redirects=False,
            )
    assert r_old.status_code == 401
    assert r_old.json() == {"detail": "Invalid or expired link."}
    assert r_new.status_code == 303


def test_e2e_callback_unsupported_type(app: FastAPI) -> None:
    """``type=recovery`` is out of scope -> 400 + ``Unsupported callback type.``."""
    with TestClient(app) as client:
        r = client.post(
            "/auth/callback",
            params={"token": "x", "type": "recovery"},
            follow_redirects=False,
        )
    assert r.status_code == 400
    assert r.json() == {"detail": "Unsupported callback type."}


# --------------------------------------------------------------------------- #
# Optional feature scaffold (DOCUMENTED, NOT ENFORCED): bind_session.
#
# The original spec calls out "magic-link from different browser/IP
# than originally requested" as a future opt-in via a ``bind_session``
# flag. The scaffold below is a placeholder so a follow-up CR has a
# clear pin to extend; the test SKIPs today because the route does
# not enforce any cross-browser binding (intentional — DOCUMENT but
# don't enforce, per the P1 ticket).
# --------------------------------------------------------------------------- #


@pytest.mark.skip(reason="bind_session is documented but not enforced today")
def test_e2e_callback_bind_session_cross_browser_placeholder() -> None:
    """Reserved test name for the future ``bind_session`` opt-in."""


# --------------------------------------------------------------------------- #
# MT-700 — __hx_state cookie path/scope audit.
#
# The Continue-tap regression hypothesis was that the ``__hx_state``
# cookie was being scoped to a path the POST would not match (e.g. ``/``
# vs ``/auth/callback``), which would silently drop the double-submit
# token and 403 every real visitor. The two tests below pin the
# attribute bag emitted by ``callback_get`` so a future refactor that
# changes ``path=`` / ``samesite=`` / ``httponly=`` flips the test
# instead of breaking prod silently.
# --------------------------------------------------------------------------- #


def test_e2e_callback_get_sets_hx_state_with_correct_path(app: FastAPI) -> None:
    """``__hx_state`` MUST be Path=/auth/callback HttpOnly SameSite=Lax.

    Failure mode prevented: an upstream Set-Cookie path drift to ``/``
    (or any path that does not prefix ``/auth/callback``) would still
    ship the cookie on the POST (broader scope is harmless), but a
    drift the OTHER way — e.g. ``Path=/auth/callback/something`` or
    ``Path=/api/auth/callback`` — would mean the browser silently
    drops the cookie on the form POST and the double-submit gate 403s
    every real visitor.
    """
    with TestClient(app) as client:
        resp = client.get(
            "/auth/callback",
            params={"token": "probe", "type": "magiclink"},
        )
    assert resp.status_code == 200
    set_cookie = resp.headers.get("set-cookie") or ""
    # Multiple Set-Cookie headers may collapse into one comma-separated
    # value depending on Starlette's Headers impl; the substring tests
    # below tolerate both shapes.
    assert "__hx_state=" in set_cookie, set_cookie
    assert "Path=/auth/callback" in set_cookie, set_cookie
    assert "HttpOnly" in set_cookie, set_cookie
    assert "SameSite=Lax".lower() in set_cookie.lower(), set_cookie


def test_e2e_callback_post_consumes_same_path_cookie(app: FastAPI) -> None:
    """The POST MUST receive the cookie set by the GET (same Path scope).

    This locks the GET → POST handoff at the cookie-jar level: if a
    future change splits the GET and POST onto different paths (or a
    proxy in front rewrites the path), the TestClient cookie jar will
    fail to ship ``__hx_state`` on the POST and the double-submit gate
    will reject — surfacing here as a 403 ``Try the link from the same
    browser.`` instead of the expected 303 redirect.
    """
    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(
            return_value=httpx.Response(
                200,
                json={"access_token": "the.jwt.token", "expires_in": 3600},
            ),
        )
        with TestClient(app) as client:
            params = {"token": "magic-link-token", "type": "magiclink"}
            form_state = _arm_state(client, params)
            # The TestClient cookie jar honours Path scoping the same
            # way a browser does — if the GET stamps Path=/something-else
            # the cookie does NOT ship on this POST and the route 403s.
            assert "__hx_state" in client.cookies, (
                "GET did not stamp __hx_state — cookie path/scope drift?"
            )
            resp = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )
    assert resp.status_code == 303, resp.text
    # Success path emits a Set-Cookie that DELETES __hx_state (Max-Age=0).
    deletion = resp.headers.get_list("set-cookie")
    burned = next(
        (c for c in deletion if c.startswith("__hx_state=") and "Max-Age=0" in c),
        None,
    )
    assert burned is not None, (
        "POST success path did not burn the one-shot __hx_state cookie."
    )
    assert "Path=/auth/callback" in burned, burned
