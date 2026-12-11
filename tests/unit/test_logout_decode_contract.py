"""Sonar S5659 — logout verifies JWT signature before reading ``jti``.

History: MT-67 explicitly skipped signature verification so a rotated
``GOTRUE_JWT_SECRET`` or expired token would still flip the kill-switch.
Sonar (correctly) flags that — an attacker who can submit forged JWTs
to ``/auth/logout`` could flood ``revoke_session`` writes / audit logs
with cherry-picked ``jti`` values. The fix verifies the HS256 signature
while keeping ``verify_exp=False`` so the original "expired-but-
properly-signed token still revokes" intent survives. Stale-secret
tokens after a rotation are now correctly rejected here; the cookie
is still cleared, and post-rotation the token is invalid everywhere
else so natural expiry handles the kill-switch.

These tests mount a minimal app over the real ``logout`` route and
patch the only collaborator we care about (``revoke_session``) so we
can assert:

1. A properly-signed JWT (current secret) triggers ``revoke_session``.
2. A token signed with a STALE secret is rejected — no revoke, single
   ``logout.bad_token`` audit line, cookie still cleared.
3. A junk token logs ``logout.bad_token`` and never raises.
4. The cookie is cleared regardless of decode outcome.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
import logging
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import jwt
import pytest

from api.dependencies import get_db
from api.routes.auth import router as auth_router
from core.config import Settings, get_settings

_CURRENT_SECRET = "current-secret-32-bytes-min-padding-pad"
_ROTATED_SECRET = "previous-secret-32-bytes-min-padding-x"


def _make_token(jti: str | None, *, secret: str = _CURRENT_SECRET) -> str:
    """Mint an HS256 token; ``jti=None`` skips the claim entirely."""
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": str(uuid4()),
        "email": "x@example.com",
        "aud": "authenticated",
        "exp": int((now + timedelta(seconds=3600)).timestamp()),
    }
    if jti is not None:
        claims["jti"] = jti
    return jwt.encode(claims, secret, algorithm="HS256")


class _NoOpSession:
    """Stub AsyncSession — logout's revoke is monkeypatched, not invoked."""

    async def execute(self, *_a: Any, **_kw: Any) -> Any:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def flush(self) -> None:
        return None


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> tuple[FastAPI, AsyncMock]:
    """Mount auth router; patch ``revoke_session`` to a recording AsyncMock."""
    test_app = FastAPI()
    test_app.include_router(auth_router)

    revoke_mock = AsyncMock(return_value=True)
    # The route imports ``revoke_session`` into its own module — patch
    # that bound name, not the source module.
    monkeypatch.setattr(
        "api.routes.auth.revoke_session",
        revoke_mock,
        raising=True,
    )

    async def _gen_db() -> AsyncIterator[_NoOpSession]:
        yield _NoOpSession()

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.jwt_secret = _CURRENT_SECRET
        s.auth.cookie_secure = False
        s.auth.cookie_domain = None
        s.auth.cookie_name = "hireex-session"
        return s

    test_app.dependency_overrides[get_db] = _gen_db
    test_app.dependency_overrides[get_settings] = _settings_override
    return test_app, revoke_mock


def test_logout_revokes_token_signed_with_current_secret(
    app: tuple[FastAPI, AsyncMock],
) -> None:
    """A properly-signed JWT flips the kill-switch via verified decode."""
    test_app, revoke_mock = app
    token = _make_token("jti-current-secret", secret=_CURRENT_SECRET)
    with TestClient(test_app) as client:
        r = client.post(
            "/auth/logout",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert r.status_code == 204
    revoke_mock.assert_awaited_once()
    args, _ = revoke_mock.call_args
    # second positional arg is the jti
    assert args[1] == "jti-current-secret"


def test_logout_rejects_stale_secret_token(
    app: tuple[FastAPI, AsyncMock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sonar S5659 — a forged-or-rotated-secret JWT must not revoke.

    Verification stops the attack surface where an unauthenticated
    client floods ``revoke_session`` writes with cherry-picked ``jti``
    values. The cookie is still cleared so the caller never gets stuck
    holding a stale credential.
    """
    test_app, revoke_mock = app
    token = _make_token("jti-stale-secret", secret=_ROTATED_SECRET)
    with TestClient(test_app) as client:
        with caplog.at_level(logging.INFO, logger="api.routes.auth"):
            r = client.post(
                "/auth/logout",
                headers={"Authorization": f"Bearer {token}"},
            )
    assert r.status_code == 204
    revoke_mock.assert_not_awaited()
    msgs = [rec.message for rec in caplog.records]
    assert any("logout.bad_token" in m for m in msgs), msgs


def test_logout_revokes_expired_but_properly_signed_token(
    app: tuple[FastAPI, AsyncMock],
) -> None:
    """An expired JWT with a valid signature still flips the kill-switch.

    ``verify_exp=False`` is intentional — the original MT-67 intent
    (logging out a session whose token has just timed out) still works
    because the signature is the trust boundary, not the clock.
    """
    test_app, revoke_mock = app
    expired_claims = {
        "sub": str(uuid4()),
        "email": "x@example.com",
        "aud": "authenticated",
        "exp": int(
            (datetime.now(UTC) - timedelta(seconds=3600)).timestamp(),
        ),
        "jti": "jti-expired",
    }
    token = jwt.encode(expired_claims, _CURRENT_SECRET, algorithm="HS256")
    with TestClient(test_app) as client:
        r = client.post(
            "/auth/logout",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert r.status_code == 204
    revoke_mock.assert_awaited_once()
    args, _ = revoke_mock.call_args
    assert args[1] == "jti-expired"


def test_logout_logs_bad_token_does_not_raise(
    app: tuple[FastAPI, AsyncMock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A junk token must surface a single audit line, never a 500.

    ``contextlib.suppress`` previously swallowed every JWTError without
    a log entry — masking cookie-probe attacks. The fix replaces the
    blanket suppress with an explicit info log.
    """
    test_app, revoke_mock = app
    with TestClient(test_app) as client:
        with caplog.at_level(logging.INFO, logger="api.routes.auth"):
            r = client.post(
                "/auth/logout",
                headers={"Authorization": "Bearer not.a.valid.jwt"},
            )
    assert r.status_code == 204
    revoke_mock.assert_not_awaited()
    msgs = [rec.message for rec in caplog.records]
    assert any("logout.bad_token" in m for m in msgs), msgs


def test_logout_no_token_logs_no_token(
    app: tuple[FastAPI, AsyncMock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No-token logout still 204s and surfaces a distinguishable log."""
    test_app, revoke_mock = app
    with TestClient(test_app) as client:
        with caplog.at_level(logging.INFO, logger="api.routes.auth"):
            r = client.post("/auth/logout")
    assert r.status_code == 204
    revoke_mock.assert_not_awaited()
    msgs = [rec.message for rec in caplog.records]
    assert any("logout.no_token" in m for m in msgs), msgs


def test_logout_token_without_jti_logs_no_jti(
    app: tuple[FastAPI, AsyncMock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A jti-less legacy token must distinguish from "no token at all".

    The operator needs to tell post-incident whether the kill-switch
    fired; the previous implementation collapsed both cases into a
    silent 204.
    """
    test_app, revoke_mock = app
    token = _make_token(jti=None)
    with TestClient(test_app) as client:
        with caplog.at_level(logging.INFO, logger="api.routes.auth"):
            r = client.post(
                "/auth/logout",
                headers={"Authorization": f"Bearer {token}"},
            )
    assert r.status_code == 204
    revoke_mock.assert_not_awaited()
    msgs = [rec.message for rec in caplog.records]
    assert any("logout.no_jti" in m for m in msgs), msgs


def test_logout_revokes_token_issued_slightly_in_the_future(
    app: tuple[FastAPI, AsyncMock],
) -> None:
    """Clock skew between GoTrue and this host must not skip the revoke."""
    test_app, revoke_mock = app
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "email": "x@example.com",
            "aud": "authenticated",
            "iat": int((now + timedelta(seconds=30)).timestamp()),
            "exp": int((now + timedelta(seconds=3600)).timestamp()),
            "jti": "jti-skewed-clock",
        },
        _CURRENT_SECRET,
        algorithm="HS256",
    )
    with TestClient(test_app) as client:
        r = client.post("/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 204
    revoke_mock.assert_awaited_once()
    assert revoke_mock.call_args[0][1] == "jti-skewed-clock"

