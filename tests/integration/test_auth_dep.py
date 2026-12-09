"""Tests for ``api.deps.auth.get_current_user`` (MT-02).

The DB dep (``api.dependencies.get_db``) is overridden with a fake
session that backs a tiny in-memory ``users`` map keyed by email. The
auth dep is exercised by mounting a one-route mini-app onto ``/jobs``
shape; the test asserts:

* missing token → 401 ``"Missing session."``,
* forged JWT → 401 ``"Invalid session."``,
* valid HS256 token → 200 + the matching ``users`` row exists,
* repeating the call does not duplicate the row (upsert path),
* non-admin against ``require_admin`` → 403,
* admin against ``require_admin`` → 200.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from jose import jwt
import pytest

from api.dependencies import get_db
from api.deps.auth import get_current_user, require_admin
from core.config import Settings, get_settings
from core.db.models import User

_SECRET = "test-secret-please-change-in-prod-32-bytes-min"


class _FakeResult:
    """Shape-compatible enough for ``result.scalar_one_or_none()``."""

    def __init__(self, row: User | None) -> None:
        self._row = row

    def scalar_one_or_none(self) -> User | None:
        return self._row


class _FakeSession:
    """Tiny session backed by a dict keyed on ``User.email``."""

    def __init__(self) -> None:
        self.store: dict[str, User] = {}
        # Mirror SQLAlchemy semantics — unsaved adds live in pending,
        # ``flush`` moves them into ``store``.
        self._pending: list[User] = []

    async def execute(self, stmt: Any, *_a: Any, **_k: Any) -> _FakeResult:
        # Minimal: extract the email from a ``select(User).where(...)``.
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        # SELECT … FROM users WHERE users.email = '<email>'
        marker = "users.email = '"
        idx = sql.find(marker)
        if idx < 0:
            return _FakeResult(None)
        rest = sql[idx + len(marker) :]
        email = rest.split("'", 1)[0]
        return _FakeResult(self.store.get(email.lower()))

    def add(self, obj: User) -> None:
        self._pending.append(obj)

    async def flush(self) -> None:
        for obj in self._pending:
            if obj.id is None:
                obj.id = uuid4()
            self.store[obj.email.lower()] = obj
        self._pending.clear()

    async def commit(self) -> None:
        await self.flush()

    async def rollback(self) -> None:
        self._pending.clear()

    async def refresh(self, obj: User) -> None:
        return None


def _make_token(
    email: str,
    *,
    secret: str = _SECRET,
    name: str | None = None,
    expires_in: int = 3600,
) -> str:
    """Mint an HS256 token with the GoTrue-shaped claims we read."""
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": str(uuid4()),
        "email": email,
        "aud": "authenticated",
        "exp": int((now + timedelta(seconds=expires_in)).timestamp()),
        "iat": int(now.timestamp()),
    }
    if name is not None:
        claims["user_metadata"] = {"name": name}
    return jwt.encode(claims, secret, algorithm="HS256")


@pytest.fixture
def fake_session() -> _FakeSession:
    return _FakeSession()


@pytest.fixture
def app(fake_session: _FakeSession) -> FastAPI:
    """Mini-app with two protected routes — one auth-only, one admin-only."""
    test_app = FastAPI()

    @test_app.get("/whoami")
    async def whoami(
        user: Annotated[User, Depends(get_current_user)],
    ) -> dict[str, Any]:
        return {"email": user.email, "is_admin": user.is_admin}

    @test_app.get("/admin/ping")
    async def admin_ping(
        _user: Annotated[User, Depends(require_admin)],
    ) -> dict[str, str]:
        return {"status": "ok"}

    async def _gen() -> Any:
        yield fake_session

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.jwt_secret = _SECRET
        return s

    test_app.dependency_overrides[get_db] = _gen
    test_app.dependency_overrides[get_settings] = _settings_override
    return test_app


def test_missing_session_returns_401(app: FastAPI) -> None:
    with TestClient(app) as client:
        r = client.get("/whoami")
    assert r.status_code == 401
    assert r.json()["detail"] == "Missing session."


def test_forged_token_returns_401(app: FastAPI) -> None:
    bad = _make_token("alice@example.com", secret="some-other-secret")
    with TestClient(app) as client:
        r = client.get("/whoami", headers={"Authorization": f"Bearer {bad}"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid session."


def test_valid_token_via_header_creates_user(
    app: FastAPI,
    fake_session: _FakeSession,
) -> None:
    token = _make_token("alice@example.com", name="Alice")
    with TestClient(app) as client:
        r = client.get("/whoami", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    assert r.json() == {"email": "alice@example.com", "is_admin": False}
    assert "alice@example.com" in fake_session.store
    assert fake_session.store["alice@example.com"].display_name == "Alice"


def test_valid_token_via_cookie_works(
    app: FastAPI,
    fake_session: _FakeSession,
) -> None:
    token = _make_token("bob@example.com")
    with TestClient(app) as client:
        client.cookies.set("hireex-session", token)
        r = client.get("/whoami")
    assert r.status_code == 200
    assert r.json()["email"] == "bob@example.com"
    assert "bob@example.com" in fake_session.store


def test_repeat_call_does_not_duplicate_user(
    app: FastAPI,
    fake_session: _FakeSession,
) -> None:
    token = _make_token("carol@example.com")
    with TestClient(app) as client:
        client.get("/whoami", headers={"Authorization": f"Bearer {token}"})
        client.get("/whoami", headers={"Authorization": f"Bearer {token}"})
    assert list(fake_session.store.keys()) == ["carol@example.com"]


def test_require_admin_rejects_non_admin(
    app: FastAPI,
    fake_session: _FakeSession,
) -> None:
    token = _make_token("non-admin@example.com")
    with TestClient(app) as client:
        r = client.get(
            "/admin/ping",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert r.status_code == 403
    assert r.json()["detail"] == "Admin only."


def test_require_admin_allows_admin(
    app: FastAPI,
    fake_session: _FakeSession,
) -> None:
    fake_session.store["admin@example.com"] = User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
    )
    token = _make_token("admin@example.com")
    with TestClient(app) as client:
        r = client.get(
            "/admin/ping",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_token_missing_email_returns_401(app: FastAPI) -> None:
    """Token signed with the right secret but no email claim → 401."""
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "aud": "authenticated",
            "exp": int((now + timedelta(seconds=3600)).timestamp()),
            "iat": int(now.timestamp()),
        },
        _SECRET,
        algorithm="HS256",
    )
    with TestClient(app) as client:
        r = client.get("/whoami", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Token missing email claim."


def test_401_responses_carry_x_auth_result_marker(app: FastAPI) -> None:
    """MT-69: every kill-switch 401 stamps ``x-auth-result: invalid``.

    The edge middleware reads this header to decide between deleting the
    session cookie (definitive) and keeping it (transient). Without the
    marker, every transient blip turned into a /login bounce + magic-
    link loop.
    """
    now = datetime.now(UTC)
    forged = _make_token("alice@example.com", secret="other-secret")
    no_email = jwt.encode(
        {
            "sub": str(uuid4()),
            "aud": "authenticated",
            "exp": int((now + timedelta(seconds=3600)).timestamp()),
        },
        _SECRET,
        algorithm="HS256",
    )
    with TestClient(app) as client:
        # Missing-token branch.
        r = client.get("/whoami")
        assert r.status_code == 401
        assert r.headers.get("x-auth-result") == "invalid", dict(r.headers)
        # Forged-signature branch.
        r = client.get(
            "/whoami",
            headers={"Authorization": f"Bearer {forged}"},
        )
        assert r.status_code == 401
        assert r.headers.get("x-auth-result") == "invalid", dict(r.headers)
        # No-email-claim branch.
        r = client.get(
            "/whoami",
            headers={"Authorization": f"Bearer {no_email}"},
        )
        assert r.status_code == 401
        assert r.headers.get("x-auth-result") == "invalid", dict(r.headers)
