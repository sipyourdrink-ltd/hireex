"""Regression: ``get_current_user`` actually swaps to the impersonated user.

MT-503 follow-up (2026-04-30): the operator (an env-listed ultra-admin)
clicked Impersonate on ``/admin/users``, the route landed
``hireex-impersonate=<target_uid>`` in the jar, and the post-redirect
``GET /auth/session`` came back as the operator's own email — not the
target's. Pre-fix root cause: the consumer side gated cookie acceptance
on ``user.is_ultra_admin`` (DB row), but per MT-130 the env allowlist
(``settings.admin.ultra_admins``) is the SOLE authority for ultra-admin
power. The row is a stale mirror flipped on first login; on a fresh
deploy / missed backfill / replication lag it can read ``False`` for an
operator the env still considers ultra-admin. The writing route
(``users_impersonate``) gates on the env allowlist via
``require_ultra_admin``, so the cookie lands but the consumer ignores it.

This regression test pins the swap behaviour against the env allowlist:

* an ultra-admin actor (env-listed, DB row ``is_ultra_admin=False``)
  with the impersonate cookie set is resolved by ``get_current_user``
  as the *target* (cookie consumed),
* a non-ultra-admin actor with the same cookie is resolved as
  themselves (cookie ignored, no privilege escalation).

Pre-fix the first assertion failed with the actor's own row coming
back — exactly the operator-blocking shape on prod.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from jose import jwt
import pytest

from api.dependencies import get_db
from api.deps.auth import get_current_user
from core.config import Settings, get_settings
from core.db.models import User
from core.llm.impersonation import impersonation_actor

_SECRET = "test-secret-please-change-in-prod-32-bytes-min"
_ULTRA_ADMIN = "admin@example.com"


class _FakeResult:
    """Shape-compatible enough for ``result.scalar_one_or_none()``."""

    def __init__(self, row: User | None) -> None:
        self._row = row

    def scalar_one_or_none(self) -> User | None:
        return self._row


class _ImpersonateFakeSession:
    """In-memory ``users`` table indexed by email AND id.

    Mirrors :class:`tests.integration.test_auth_dep._FakeSession` but
    also serves the ``select(User).where(User.id == target_uid)`` lookup
    the impersonation branch issues. Auth dep upserts (``email == ...``)
    drop into ``store`` keyed on the lower-cased email; fixture pre-seeds
    are mirrored into both indices so the dep can resolve them via
    either path.
    """

    def __init__(self) -> None:
        self.by_email: dict[str, User] = {}
        self.by_id: dict[UUID, User] = {}
        self._pending: list[User] = []

    def seed(self, user: User) -> None:
        """Pre-seed a row so both email + id lookups resolve it."""
        self.by_email[user.email.lower()] = user
        self.by_id[user.id] = user

    async def execute(self, stmt: Any, *_a: Any, **_k: Any) -> _FakeResult:
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        # ``set_session_user`` issues raw text() statements with no WHERE
        # clause we care about. Skip them by returning an empty result.
        if "users." not in sql:
            return _FakeResult(None)
        # SELECT … FROM users WHERE users.email = '<email>'
        email_marker = "users.email = '"
        idx = sql.find(email_marker)
        if idx >= 0:
            rest = sql[idx + len(email_marker) :]
            email = rest.split("'", 1)[0]
            return _FakeResult(self.by_email.get(email.lower()))
        # SELECT … FROM users WHERE users.id = '<uuid>'
        id_marker = "users.id = '"
        idx = sql.find(id_marker)
        if idx >= 0:
            rest = sql[idx + len(id_marker) :]
            raw = rest.split("'", 1)[0]
            try:
                uid = UUID(raw)
            except ValueError:
                return _FakeResult(None)
            return _FakeResult(self.by_id.get(uid))
        return _FakeResult(None)

    def add(self, obj: User) -> None:
        self._pending.append(obj)

    async def flush(self) -> None:
        for obj in self._pending:
            if obj.id is None:
                obj.id = uuid4()
            self.seed(obj)
        self._pending.clear()

    async def commit(self) -> None:
        await self.flush()

    async def rollback(self) -> None:
        self._pending.clear()

    async def refresh(self, _obj: User) -> None:
        return None


def _make_token(email: str) -> str:
    """Mint an HS256 token the auth dep accepts (GoTrue claim shape)."""
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": str(uuid4()),
        "email": email,
        "aud": "authenticated",
        "exp": int((now + timedelta(hours=1)).timestamp()),
        "iat": int(now.timestamp()),
    }
    return jwt.encode(claims, _SECRET, algorithm="HS256")


@pytest.fixture
def session() -> _ImpersonateFakeSession:
    return _ImpersonateFakeSession()


@pytest.fixture(autouse=True)
def _stub_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit write hits the real ``admin_audit`` table — stub it."""
    from core.admin import audit as audit_mod

    async def _noop(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(audit_mod, "write_audit", _noop)


@pytest.fixture
def app(session: _ImpersonateFakeSession) -> FastAPI:
    """Mini-app exposing ``/whoami`` so the resolved identity is visible."""
    test_app = FastAPI()

    @test_app.get("/whoami")
    async def whoami(
        user: Annotated[User, Depends(get_current_user)],
    ) -> dict[str, Any]:
        return {
            "email": user.email,
            "id": str(user.id),
            "real_user_email": getattr(
                getattr(user, "_real_user", None), "email", None
            ),
        }

    @test_app.get("/llm-marker")
    async def llm_marker(
        user: Annotated[User, Depends(get_current_user)],
    ) -> dict[str, Any]:
        # The request marker the LLM backend checks before any model call.
        return {"actor": impersonation_actor()}

    async def _db() -> Any:
        yield session

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.jwt_secret = _SECRET
        # Env allowlist — the SOLE authority for ultra-admin power
        # (MT-130). Mirrors prod where ``HIREEX_ADMIN__ULTRA_ADMINS``
        # is pinned in ``.env.preserve``.
        s.admin.ultra_admins = [_ULTRA_ADMIN]
        return s

    test_app.dependency_overrides[get_db] = _db
    test_app.dependency_overrides[get_settings] = _settings_override
    return test_app


def test_ultra_admin_with_stale_row_swaps_to_target(
    app: FastAPI,
    session: _ImpersonateFakeSession,
) -> None:
    """MT-503 follow-up: env allowlist is authoritative for cookie consume.

    Seed the operator with ``is_ultra_admin=False`` on the row (the
    stale-mirror shape that triggered the prod bug) but list their
    email in ``settings.admin.ultra_admins``. The dep MUST resolve the
    request as the *target* user — pre-fix it returned the operator
    because the gate read the row, not the env.
    """
    actor = User(
        id=uuid4(),
        email=_ULTRA_ADMIN,
        is_admin=True,
        is_ultra_admin=False,  # stale mirror — env still says ultra-admin
        plan="free",
    )
    target = User(
        id=uuid4(),
        email="target@example.com",
        is_admin=False,
        is_ultra_admin=False,
        plan="free",
    )
    session.seed(actor)
    session.seed(target)

    token = _make_token(_ULTRA_ADMIN)
    with TestClient(app) as client:
        client.cookies.set("hireex-session", token)
        client.cookies.set("hireex-impersonate", str(target.id))
        r = client.get("/whoami")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] == "target@example.com", (
        "MT-503 follow-up regression: cookie was set but the dep "
        "resolved the request as the actor instead of the target. "
        "Likely the gate is reading user.is_ultra_admin (row) again "
        "instead of is_ultra_admin_email(...) (env allowlist)."
    )
    assert body["id"] == str(target.id)
    # ``_real_user`` ride-along — middleware reads this for impersonation
    # banners and audit ``impersonated_by`` payloads.
    assert body["real_user_email"] == _ULTRA_ADMIN


def test_host_prefixed_impersonate_cookie_also_swaps(
    app: FastAPI,
    session: _ImpersonateFakeSession,
) -> None:
    """The ``__Host-`` prefixed cookie name is honoured the same way.

    Production host-only deploys emit ``__Host-hireex-impersonate``
    (no Domain attribute, Secure required). The dep reads both names
    so a rolling rename does not strand a live session.
    """
    actor = User(
        id=uuid4(),
        email=_ULTRA_ADMIN,
        is_admin=True,
        is_ultra_admin=False,
        plan="free",
    )
    target = User(
        id=uuid4(),
        email="other-target@example.com",
        is_admin=False,
        plan="free",
    )
    session.seed(actor)
    session.seed(target)

    token = _make_token(_ULTRA_ADMIN)
    with TestClient(app) as client:
        client.cookies.set("hireex-session", token)
        client.cookies.set("__Host-hireex-impersonate", str(target.id))
        r = client.get("/whoami")

    assert r.status_code == 200, r.text
    assert r.json()["email"] == "other-target@example.com"


def test_non_ultra_admin_cannot_consume_impersonate_cookie(
    app: FastAPI,
    session: _ImpersonateFakeSession,
) -> None:
    """Cookie-with-no-power: a non-ultra-admin actor stays as themselves.

    Defence-in-depth: even if some upstream tampering lands the
    cookie in a non-privileged actor's jar, the dep MUST NOT swap
    identity. The env allowlist is the gate; the ``users_impersonate``
    route's ``require_ultra_admin`` is the front door but the dep is
    the back door.
    """
    actor = User(
        id=uuid4(),
        email="random-user@example.com",
        is_admin=False,
        is_ultra_admin=False,
        plan="free",
    )
    target = User(
        id=uuid4(),
        email="target2@example.com",
        is_admin=False,
        plan="free",
    )
    session.seed(actor)
    session.seed(target)

    token = _make_token("random-user@example.com")
    with TestClient(app) as client:
        client.cookies.set("hireex-session", token)
        client.cookies.set("hireex-impersonate", str(target.id))
        r = client.get("/whoami")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] == "random-user@example.com", (
        "Privilege-escalation regression: a non-ultra-admin should "
        "not be able to swap identity by attaching an impersonation "
        "cookie. The env allowlist gate must reject the consume."
    )
    assert body["real_user_email"] is None


def test_ultra_admin_with_db_flag_set_still_swaps(
    app: FastAPI,
    session: _ImpersonateFakeSession,
) -> None:
    """Sanity check: the env-allowlist gate keeps working when row agrees.

    The post-fix gate is env-only; this test pins that the happy path
    (row also flipped) is unaffected, so MT-503 follow-up does not
    silently re-introduce the row-trust pre-MT-130 behaviour.
    """
    actor = User(
        id=uuid4(),
        email=_ULTRA_ADMIN,
        is_admin=True,
        is_ultra_admin=True,  # row agrees with env — happy path
        plan="free",
    )
    target = User(
        id=uuid4(),
        email="target3@example.com",
        is_admin=False,
        plan="free",
    )
    session.seed(actor)
    session.seed(target)

    token = _make_token(_ULTRA_ADMIN)
    with TestClient(app) as client:
        client.cookies.set("hireex-session", token)
        client.cookies.set("hireex-impersonate", str(target.id))
        r = client.get("/whoami")

    assert r.status_code == 200, r.text
    assert r.json()["email"] == "target3@example.com"


def test_impersonated_request_marks_model_calls_refused(
    app: FastAPI,
    session: _ImpersonateFakeSession,
) -> None:
    """Review M2: an impersonated request carries the admin as LLM marker.

    The backend refuses every model call while the marker is set, so an
    admin cannot spend the target's own provider key. A plain request
    (or a refused cookie) leaves the marker clear.
    """
    actor = User(
        id=uuid4(),
        email=_ULTRA_ADMIN,
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )
    target = User(id=uuid4(), email="target4@example.com", is_admin=False, plan="free")
    other = User(
        id=uuid4(), email="plain-user@example.com", is_admin=False, plan="free"
    )
    session.seed(actor)
    session.seed(target)
    session.seed(other)

    with TestClient(app) as client:
        client.cookies.set("hireex-session", _make_token(_ULTRA_ADMIN))
        client.cookies.set("hireex-impersonate", str(target.id))
        impersonated = client.get("/llm-marker")
    with TestClient(app) as client:
        client.cookies.set("hireex-session", _make_token("plain-user@example.com"))
        client.cookies.set("hireex-impersonate", str(target.id))
        plain = client.get("/llm-marker")

    assert impersonated.status_code == 200, impersonated.text
    assert impersonated.json() == {"actor": str(actor.id)}
    assert plain.status_code == 200, plain.text
    assert plain.json() == {"actor": None}
