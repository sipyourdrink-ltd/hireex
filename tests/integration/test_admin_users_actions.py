"""MT-810 — coverage for the new ``/admin/users`` action surface.

Five contract guarantees:

* ``GET /admin/users/{uid}`` returns the detail panel, including
  ``last_score_at`` / ``last_ingest_at`` / ``failed_jobs_24h``.
* ``POST /admin/users/{uid}/plan`` flips ``users.plan`` and writes a
  ``set_plan`` audit row; same-plan calls are no-ops.
* ``POST /admin/users/{uid}/wallet`` credits the wallet, updates
  lifetime topup, and writes a ``manual_adjustment`` ledger row.
* ``POST /admin/users/{uid}/restore`` clears ``deleted_at``; alive
  rows 404 to keep the operation idempotent.
* ``POST /admin/users/bulk`` accepts ``soft_delete`` / ``set_plan``
  with a UUID list (cap 200), normalising every UUID upfront.
* ``GET /admin/users/export.csv`` streams the same rows as the list
  endpoint, capped at 10k rows + audit row written.
* List-endpoint sort/filter axes accept the allowlisted values and
  reject everything else with 422.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User


# ----------------------------------------------------------------------------
# Tiny stand-in for the bits of AsyncSession the routes touch. We capture
# every ``execute`` call's SQL + bound params so each test can assert on
# the exact contract without spinning a real Postgres.
# ----------------------------------------------------------------------------
class _Mappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def one_or_none(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _Result:
    def __init__(
        self,
        rows: list[dict[str, Any]] | None = None,
        scalar: Any = None,
    ) -> None:
        self._rows = rows or []
        self._scalar = scalar

    def mappings(self) -> _Mappings:
        return _Mappings(self._rows)

    def scalar_one(self) -> Any:
        return self._scalar

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def scalar(self) -> Any:
        return self._scalar


class _Session:
    """Programmable async-session double — register handlers per SQL fragment."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.handlers: list[tuple[str, Any]] = []

    def on(self, marker: str, factory: Any) -> None:
        """Register a SQL→result mapping; first match wins."""
        self.handlers.append((marker, factory))

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _Result:
        sql = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        call = {"sql": sql, "params": dict(params)}
        self.calls.append(call)
        for marker, factory in self.handlers:
            if marker in sql:
                out = factory(call) if callable(factory) else factory
                return out if isinstance(out, _Result) else _Result(out)
        return _Result()

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


def _admin_user() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )


def _target_row(
    *,
    uid: UUID | None = None,
    email: str = "target@example.com",
    plan: str = "free",
    deleted_at: Any = None,
    wallet_balance: int = 0,
    has_nerd_pack: bool = False,
    nerd_pack_until: Any = None,
) -> dict[str, Any]:
    return {
        "id": uid or uuid4(),
        "email": email,
        "display_name": None,
        "is_admin": False,
        "is_ultra_admin": False,
        "plan": plan,
        "has_nerd_pack": has_nerd_pack,
        "nerd_pack_until": nerd_pack_until,
        "org_id": None,
        "deleted_at": deleted_at,
        "billing_customer_id": None,
        "billing_subscription_id": None,
        "plan_started_at": None,
        "plan_renews_at": None,
        "pro_taster_quota_used_in_cycle": 0,
        "payment_grace_until": None,
        "openrouter_key_hash": None,
        "openrouter_key_id": None,
        "wallet_balance_cents": wallet_balance,
        "wallet_lifetime_topup_cents": 0,
        "monthly_credit_cents": 0,
        "monthly_credit_resets_at": None,
        "openrouter_limit_cents": 0,
        "created_at": None,
        "last_active_at": None,
        "profile_embedding": None,
    }


def _build_app(session: _Session, user: User, *, ultra: bool = True) -> FastAPI:
    """Wire dependency overrides for the admin router.

    ``ultra=False`` makes ``require_ultra_admin`` raise 403 so the
    tests can prove the gate without a fully-mocked auth stack.
    """
    app = FastAPI()
    app.include_router(build_admin_router())

    def _settings() -> Settings:
        s = Settings()
        s.admin.ultra_admins = ["admin@example.com"]
        return s

    async def _db() -> AsyncIterator[Any]:
        yield session

    def _ultra_gate() -> User:
        if not ultra:
            from fastapi import HTTPException, status

            raise HTTPException(status.HTTP_403_FORBIDDEN, "denied")
        return user

    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_admin] = lambda: user
    app.dependency_overrides[require_ultra_admin] = _ultra_gate
    return app


# ----------------------------------------------------------------------------
# GET /admin/users/{uid}
# ----------------------------------------------------------------------------
def test_user_detail_returns_panel_with_extras() -> None:
    """MT-810 — detail panel exposes last_score/last_ingest/failed_jobs_24h."""
    session = _Session()
    target_uid = uuid4()
    target = _target_row(uid=target_uid, email="t@ex.com", plan="plus")
    session.on("SELECT * FROM users WHERE id =", _Result([target]))
    session.on(
        "AS last_score_at",
        _Result(
            [
                {
                    "last_score_at": None,
                    "last_ingest_at": None,
                    "failed_jobs_24h": 3,
                    "total_spend_cents": 1234,
                    "agent_runs_7d": 5,
                }
            ],
        ),
    )
    session.on("FROM wallet_ledger", _Result([]))
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get(f"/admin/users/{target_uid}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] == "t@ex.com"
    assert body["plan"] == "plus"
    assert body["failed_jobs_24h"] == 3
    assert body["total_spend_cents"] == 1234
    assert body["agent_runs_7d"] == 5
    assert body["wallet_ledger_recent"] == []


def test_user_detail_404_on_missing() -> None:
    """MT-810 — unknown UUID 404s rather than 500."""
    session = _Session()
    session.on("SELECT * FROM users WHERE id =", _Result([]))
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get(f"/admin/users/{uuid4()}")
    assert r.status_code == 404, r.text


def test_user_detail_400_on_bad_uuid() -> None:
    """MT-810 — non-UUID path 400s up front."""
    session = _Session()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/users/not-a-uuid")
    assert r.status_code == 400, r.text


# ----------------------------------------------------------------------------
# POST /admin/users/{uid}/plan
# ----------------------------------------------------------------------------
def test_plan_flip_updates_row_and_audits() -> None:
    """MT-810 — plan flip writes UPDATE + audit row."""
    session = _Session()
    target_uid = uuid4()
    session.on(
        "SELECT * FROM users WHERE id =",
        _Result([_target_row(uid=target_uid, plan="free")]),
    )
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            f"/admin/users/{target_uid}/plan",
            json={"plan": "pro", "note": "manual upgrade"},
        )
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "ok", "email": "target@example.com", "plan": "pro"}
    update_calls = [c for c in session.calls if "UPDATE users" in c["sql"]]
    assert len(update_calls) == 1
    assert update_calls[0]["params"]["new_plan"] == "pro"
    audit_calls = [c for c in session.calls if "INSERT INTO admin_audit" in c["sql"]]
    assert len(audit_calls) == 1
    assert audit_calls[0]["params"]["action"] == "set_plan"


def test_plan_flip_noop_when_already_on_target() -> None:
    """MT-810 — flipping to the current plan returns ``noop`` without UPDATE."""
    session = _Session()
    target_uid = uuid4()
    session.on(
        "SELECT * FROM users WHERE id =",
        _Result([_target_row(uid=target_uid, plan="pro")]),
    )
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(f"/admin/users/{target_uid}/plan", json={"plan": "pro"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "noop"
    assert not any("UPDATE users SET plan" in c["sql"] for c in session.calls)


def test_plan_flip_rejects_unknown_plan() -> None:
    """MT-810 — ``plan`` is allowlisted to ``free|plus|pro``."""
    session = _Session()
    target_uid = uuid4()
    session.on(
        "SELECT * FROM users WHERE id =",
        _Result([_target_row(uid=target_uid, plan="free")]),
    )
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            f"/admin/users/{target_uid}/plan",
            json={"plan": "enterprise"},
        )
    assert r.status_code == 422, r.text


def test_plan_flip_rejects_deleted_user() -> None:
    """MT-810 — soft-deleted target 409s rather than mutating a tombstone."""
    session = _Session()
    target_uid = uuid4()
    session.on(
        "SELECT * FROM users WHERE id =",
        _Result(
            [_target_row(uid=target_uid, plan="free", deleted_at="2026-04-30")],
        ),
    )
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(f"/admin/users/{target_uid}/plan", json={"plan": "pro"})
    assert r.status_code == 409, r.text


# ----------------------------------------------------------------------------
# POST /admin/users/{uid}/wallet
# ----------------------------------------------------------------------------
def test_wallet_grant_credits_balance_and_writes_ledger() -> None:
    """MT-810 — wallet grant updates balance + lifetime topup + ledger row."""
    session = _Session()
    target_uid = uuid4()
    session.on(
        "SELECT * FROM users WHERE id =",
        _Result([_target_row(uid=target_uid, wallet_balance=500)]),
    )
    session.on(
        "RETURNING wallet_balance_cents",
        _Result(scalar=2500),
    )
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            f"/admin/users/{target_uid}/wallet",
            json={"amount_cents": 2000, "note": "test grant"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["amount_cents"] == 2000
    assert body["balance_after_cents"] == 2500
    assert any("wallet_lifetime_topup_cents" in c["sql"] for c in session.calls)
    assert any("INSERT INTO wallet_ledger" in c["sql"] for c in session.calls)
    assert any(
        c["params"].get("action") == "wallet_grant"
        for c in session.calls
        if "INSERT INTO admin_audit" in c["sql"]
    )


def test_wallet_grant_rejects_zero_amount() -> None:
    """MT-810 — amount must be ≥1 cent (also ≤$10k)."""
    session = _Session()
    target_uid = uuid4()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            f"/admin/users/{target_uid}/wallet",
            json={"amount_cents": 0},
        )
    assert r.status_code == 422, r.text


def test_wallet_grant_rejects_excessive_amount() -> None:
    """MT-810 — $10k cap blocks accidental nine-digit topups."""
    session = _Session()
    target_uid = uuid4()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            f"/admin/users/{target_uid}/wallet",
            json={"amount_cents": 10_000_000},
        )
    assert r.status_code == 422, r.text


# ----------------------------------------------------------------------------
# POST /admin/users/{uid}/nerd-pack (MT-979)
# ----------------------------------------------------------------------------
def test_nerd_pack_grant_without_until_defaults_to_30d() -> None:
    """MT-979 — grant with ``until=None`` + null current → +30d default."""
    session = _Session()
    target_uid = uuid4()
    session.on(
        "SELECT * FROM users WHERE id =",
        _Result([_target_row(uid=target_uid)]),
    )
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            f"/admin/users/{target_uid}/nerd-pack",
            json={"enabled": True},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["has_nerd_pack"] is True
    assert body["nerd_pack_until"] is not None
    update_calls = [
        c
        for c in session.calls
        if "UPDATE users" in c["sql"] and "has_nerd_pack = TRUE" in c["sql"]
    ]
    assert len(update_calls) == 1
    audit_calls = [c for c in session.calls if "INSERT INTO admin_audit" in c["sql"]]
    assert len(audit_calls) == 1
    assert audit_calls[0]["params"]["action"] == "nerd_pack_grant"


def test_nerd_pack_grant_with_explicit_until_persists() -> None:
    """MT-979 — explicit ``until`` overrides the 30d default + audits it."""
    session = _Session()
    target_uid = uuid4()
    session.on(
        "SELECT * FROM users WHERE id =",
        _Result([_target_row(uid=target_uid)]),
    )
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            f"/admin/users/{target_uid}/nerd-pack",
            json={"enabled": True, "until": "2026-12-31T23:59:59+00:00"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["has_nerd_pack"] is True
    assert body["nerd_pack_until"].startswith("2026-12-31")
    update_calls = [
        c
        for c in session.calls
        if "UPDATE users" in c["sql"] and "has_nerd_pack = TRUE" in c["sql"]
    ]
    assert len(update_calls) == 1
    assert update_calls[0]["params"]["until"].startswith("2026-12-31")
    audit_calls = [c for c in session.calls if "INSERT INTO admin_audit" in c["sql"]]
    assert audit_calls[0]["params"]["action"] == "nerd_pack_grant"
    assert "2026-12-31" in audit_calls[0]["params"]["payload"]


def test_nerd_pack_revoke_clears_flag_and_until() -> None:
    """MT-979 — revoke wipes ``has_nerd_pack`` AND ``nerd_pack_until``."""
    session = _Session()
    target_uid = uuid4()
    session.on(
        "SELECT * FROM users WHERE id =",
        _Result(
            [
                _target_row(
                    uid=target_uid,
                    has_nerd_pack=True,
                    nerd_pack_until=datetime(2026, 6, 1, tzinfo=UTC),
                ),
            ],
        ),
    )
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            f"/admin/users/{target_uid}/nerd-pack",
            json={"enabled": False},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["has_nerd_pack"] is False
    assert body["nerd_pack_until"] is None
    update_calls = [
        c
        for c in session.calls
        if "UPDATE users" in c["sql"] and "has_nerd_pack = FALSE" in c["sql"]
    ]
    assert len(update_calls) == 1
    assert "nerd_pack_until = NULL" in update_calls[0]["sql"]
    audit_calls = [c for c in session.calls if "INSERT INTO admin_audit" in c["sql"]]
    assert audit_calls[0]["params"]["action"] == "nerd_pack_revoke"


def test_nerd_pack_403_when_not_ultra_admin() -> None:
    """MT-979 — non-ultra-admins are blocked at the dependency layer."""
    session = _Session()
    target_uid = uuid4()
    app = _build_app(session, _admin_user(), ultra=False)
    with TestClient(app) as client:
        r = client.post(
            f"/admin/users/{target_uid}/nerd-pack",
            json={"enabled": True},
        )
    assert r.status_code == 403, r.text
    assert not any("INSERT INTO admin_audit" in c["sql"] for c in session.calls)
    assert not any("UPDATE users" in c["sql"] for c in session.calls)


# ----------------------------------------------------------------------------
# POST /admin/users/{uid}/restore
# ----------------------------------------------------------------------------
def test_restore_clears_deleted_at() -> None:
    """MT-810 — restore on a tombstoned row clears ``deleted_at``."""
    session = _Session()
    target_uid = uuid4()
    session.on(
        "SELECT * FROM users WHERE id =",
        _Result(
            [_target_row(uid=target_uid, deleted_at="2026-04-30T00:00:00Z")],
        ),
    )
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(f"/admin/users/{target_uid}/restore", json={})
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "restored", "email": "target@example.com"}
    assert any("UPDATE users SET deleted_at = NULL" in c["sql"] for c in session.calls)


def test_restore_404_on_alive_user() -> None:
    """MT-810 — restoring a row that is alive 404s (idempotent contract)."""
    session = _Session()
    target_uid = uuid4()
    session.on(
        "SELECT * FROM users WHERE id =",
        _Result([_target_row(uid=target_uid, deleted_at=None)]),
    )
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(f"/admin/users/{target_uid}/restore", json={})
    assert r.status_code == 404, r.text


# ----------------------------------------------------------------------------
# POST /admin/users/bulk
# ----------------------------------------------------------------------------
def test_bulk_soft_delete_runs_one_update_per_uid() -> None:
    """MT-810 — bulk soft-delete fans out one UPDATE per UUID."""
    session = _Session()
    ids = [str(uuid4()) for _ in range(3)]
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            "/admin/users/bulk",
            json={"action": "soft_delete", "user_ids": ids},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["action"] == "soft_delete"
    assert body["result_count"] == 3
    update_calls = [
        c
        for c in session.calls
        if "UPDATE users" in c["sql"] and "deleted_at = now()" in c["sql"]
    ]
    assert len(update_calls) == 3


def test_bulk_set_plan_requires_plan_param() -> None:
    """MT-810 — set_plan without ``plan`` 400s before any UPDATE."""
    session = _Session()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            "/admin/users/bulk",
            json={"action": "set_plan", "user_ids": [str(uuid4())]},
        )
    assert r.status_code == 400, r.text


def test_bulk_rejects_invalid_uuid_in_batch() -> None:
    """MT-810 — one invalid UUID rejects the entire batch."""
    session = _Session()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            "/admin/users/bulk",
            json={
                "action": "soft_delete",
                "user_ids": [str(uuid4()), "not-a-uuid"],
            },
        )
    assert r.status_code == 400, r.text
    # No UPDATE landed.
    assert not any("UPDATE users" in c["sql"] for c in session.calls)


def test_bulk_rejects_oversize_batch() -> None:
    """MT-810 — ``user_ids`` is capped at 200 entries."""
    session = _Session()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.post(
            "/admin/users/bulk",
            json={
                "action": "soft_delete",
                "user_ids": [str(uuid4()) for _ in range(201)],
            },
        )
    assert r.status_code == 422, r.text


# ----------------------------------------------------------------------------
# GET /admin/users/export.csv
# ----------------------------------------------------------------------------
def test_export_csv_streams_with_audit() -> None:
    """MT-810 — CSV export streams the same columns + writes audit row."""
    session = _Session()

    def _list_factory(_call: dict[str, Any]) -> _Result:
        rows = [
            {
                "id": str(uuid4()),
                "email": "u@ex.com",
                "plan": "free",
                "has_nerd_pack": False,
                "is_admin": False,
                "is_ultra_admin": False,
                "created_at": None,
                "last_active_at": None,
                "deleted_at": None,
                "wallet_balance_cents": 0,
                "monthly_credit_cents": 0,
                "billing_customer_id": None,
                "plan_started_at": None,
                "total_spend_cents": 0,
                "agent_runs_7d": 0,
                "failed_jobs_24h": 0,
                "last_score_at": None,
                "last_ingest_at": None,
                "total_count": 1,
            },
        ]
        return _Result(rows)

    session.on("WITH base AS", _list_factory)
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/users/export.csv")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    body = r.text
    assert "email,plan" in body.split("\n")[0]
    assert "u@ex.com" in body
    audit_calls = [c for c in session.calls if "INSERT INTO admin_audit" in c["sql"]]
    assert any(c["params"]["action"] == "export_users_csv" for c in audit_calls)


# ----------------------------------------------------------------------------
# Sort/filter axes — list endpoint
# ----------------------------------------------------------------------------
def test_list_accepts_allowed_sort_axis() -> None:
    """MT-810 — ``sort=spend&dir=asc`` is accepted and threaded into ORDER BY."""
    session = _Session()
    session.on("WITH base AS", _Result([]))
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/users?sort=spend&dir=asc")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sort"] == "spend"
    assert body["dir"] == "asc"
    list_call = next(c for c in session.calls if "WITH base AS" in c["sql"])
    assert "spend.total_spend_cents" in list_call["sql"]
    assert " ASC " in list_call["sql"]


def test_list_rejects_unknown_sort() -> None:
    """MT-810 — operator-supplied sort axis is allowlisted (422 on miss)."""
    session = _Session()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/users?sort=password_hash")
    assert r.status_code == 422, r.text


def test_list_filters_pass_typed_binds() -> None:
    """MT-810 — every typed filter goes through ``CAST(:p AS <type>)``."""
    session = _Session()
    session.on("WITH base AS", _Result([]))
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get(
            "/admin/users?is_admin=true&is_ultra_admin=false"
            "&has_nerd_pack=true&include_deleted=true",
        )
    assert r.status_code == 200, r.text
    list_call = next(c for c in session.calls if "WITH base AS" in c["sql"])
    p = list_call["params"]
    assert p["is_admin_filter"] is True
    assert p["is_ultra_admin_filter"] is False
    assert p["has_nerd_pack_filter"] is True
    assert p["include_deleted"] is True
    assert "CAST(:is_admin_filter AS BOOLEAN)" in list_call["sql"]
    assert "CAST(:has_nerd_pack_filter AS BOOLEAN)" in list_call["sql"]


def test_list_total_count_extracted_from_first_row() -> None:
    """MT-810 — list response carries ``total_count`` from the parallel CTE."""
    session = _Session()
    rows = [
        {
            "id": str(uuid4()),
            "email": f"u{i}@ex.com",
            "plan": "free",
            "has_nerd_pack": False,
            "is_admin": False,
            "is_ultra_admin": False,
            "created_at": None,
            "last_active_at": None,
            "deleted_at": None,
            "wallet_balance_cents": 0,
            "monthly_credit_cents": 0,
            "billing_customer_id": None,
            "plan_started_at": None,
            "total_spend_cents": 0,
            "agent_runs_7d": 0,
            "failed_jobs_24h": 0,
            "last_score_at": None,
            "last_ingest_at": None,
            "total_count": 137,
        }
        for i in range(2)
    ]
    session.on("WITH base AS", _Result(rows))
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/users")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total_count"] == 137
    # ``total_count`` should not leak into the per-row payload.
    for row in body["users"]:
        assert "total_count" not in row
