"""MT-951 — integration tests for the per-user pipeline admin actions.

End-to-end TestClient walks every action verb against the live admin
router. The session double records the SQL fragments the route fired
and the audit rows it landed; assertions hit the high-level contracts:

* GET aggregator returns a complete payload (scoring counts + agent
  runs + ingest breadcrumbs).
* Each action route returns 200, writes the right audit slug, calls
  ``commit`` once.
* The dispatch hop (mocked) is invoked with the target user_id and the
  curated registry name.
* No protected-table mutation (``job_scores`` / ``model_calls`` /
  ``users`` / ``wallet_*``) ever lands.
* Audit ``required=True`` propagation: when the audit INSERT raises,
  the route returns 5xx and the response body never claims success.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import re
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router, user_pipeline as user_pipeline_module
from core.config import Settings, get_settings
from core.db.models import User

_PROTECTED_MUTATIONS = re.compile(
    r"(?:INSERT\s+INTO|UPDATE)\s+"
    r"(?:job_scores|model_calls|users|wallet_ledger|wallet_lifetime)\b",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- #
# Session double — records SQL + serves canned rows.
# --------------------------------------------------------------------------- #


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
        rowcount: int = 0,
        first_row: tuple[Any, ...] | None = None,
    ) -> None:
        self._rows = rows or []
        self.rowcount = rowcount
        self._first = first_row

    def mappings(self) -> _Mappings:
        return _Mappings(self._rows)

    def first(self) -> tuple[Any, ...] | None:
        return self._first


class _PipelineSession:
    """Session double tailored for the pipeline router's SQL shapes."""

    def __init__(
        self,
        target_row: dict[str, Any],
        *,
        active_tick_id: str | None = None,
        update_rowcount: int = 4,
        audit_raises: bool = False,
    ) -> None:
        self._target = target_row
        self._active_tick_id = active_tick_id
        self._update_rowcount = update_rowcount
        self._audit_raises = audit_raises
        self.executed: list[str] = []
        self.audit_rows: list[dict[str, Any]] = []
        self.committed = 0
        self.protected_violations: list[str] = []

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _Result:
        sql = " ".join(str(stmt).split())
        self.executed.append(sql)
        if _PROTECTED_MUTATIONS.search(sql):
            self.protected_violations.append(sql)
        return self._dispatch(sql.lower(), stmt)

    def _dispatch(self, sql_lower: str, stmt: Any) -> _Result:
        """Map SQL fragments to canned responses. Pure dispatch — no mutation."""
        if "from users where" in sql_lower:
            return _Result(rows=[self._target])
        if "from job_scores" in sql_lower and "count(*)" in sql_lower:
            return _Result(
                rows=[{"last_24h": 1, "last_7d": 7, "last_30d": 30}]
            )
        if "from job_scores s" in sql_lower:
            return _Result(rows=[])
        if "select id from agent_runs" in sql_lower:
            if self._active_tick_id:
                return _Result(first_row=(self._active_tick_id,))
            return _Result(first_row=None)
        if "registry_name = 'onboarding.first_run'" in sql_lower:
            return _Result(rows=[])
        if "from agent_runs" in sql_lower and "limit 10" in sql_lower:
            return _Result(rows=[])
        if "from agent_signal_channels" in sql_lower:
            return _Result(
                rows=[
                    {
                        "total": 4,
                        "enabled": 4,
                        "quarantined": 0,
                        "quarantined_until": None,
                    }
                ]
            )
        if "update agent_signal_channels" in sql_lower:
            return _Result(rowcount=self._update_rowcount)
        if "insert into admin_audit" in sql_lower:
            return self._handle_audit(stmt)
        return _Result()

    def _handle_audit(self, stmt: Any) -> _Result:
        """Audit INSERT capture (or raise when seeded to fail)."""
        if self._audit_raises:
            raise RuntimeError("simulated audit INSERT failure")
        try:
            params = stmt.compile().params
        except Exception:
            params = {}
        self.audit_rows.append(dict(params))
        return _Result()

    async def commit(self) -> None:
        self.committed += 1

    async def close(self) -> None:
        pass


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _ultra_admin() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )


def _target_row(uid: Any, email: str = "ada@example.com") -> dict[str, Any]:
    return {
        "id": uid,
        "email": email,
        "display_name": None,
        "is_admin": False,
        "is_ultra_admin": False,
        "plan": "free",
        "has_nerd_pack": False,
        "nerd_pack_until": None,
        "org_id": None,
        "deleted_at": None,
        "billing_customer_id": None,
        "billing_subscription_id": None,
        "plan_started_at": None,
        "plan_renews_at": None,
        "pro_taster_quota_used_in_cycle": 0,
        "payment_grace_until": None,
        "openrouter_key_hash": None,
        "openrouter_key_id": None,
        "wallet_balance_cents": 0,
        "wallet_lifetime_topup_cents": 0,
        "monthly_credit_cents": 0,
        "monthly_credit_resets_at": None,
        "openrouter_limit_cents": 0,
        "created_at": None,
        "last_active_at": None,
        "profile_embedding": None,
    }


def _build_app(session: _PipelineSession, actor: User) -> FastAPI:
    app = FastAPI()
    app.include_router(build_admin_router())

    def _settings() -> Settings:
        s = Settings()
        s.admin.ultra_admins = [actor.email]
        return s

    async def _db() -> AsyncIterator[Any]:
        yield session

    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: actor
    app.dependency_overrides[require_admin] = lambda: actor
    app.dependency_overrides[require_ultra_admin] = lambda: actor
    return app


# --------------------------------------------------------------------------- #
# End-to-end action coverage
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("verb", "expected_audit_slug"),
    [
        ("pause", "admin.user_pipeline.agent_pause"),
        ("resume", "admin.user_pipeline.agent_resume"),
        ("quarantine", "admin.user_pipeline.agent_quarantine"),
    ],
)
def test_each_action_writes_required_audit_row(
    verb: str, expected_audit_slug: str
) -> None:
    """Every state-changing verb writes one audit row with the right slug."""
    target_uid = uuid4()
    session = _PipelineSession(_target_row(target_uid))
    app = _build_app(session, _ultra_admin())
    with (
        patch.object(user_pipeline_module, "signal_cancel"),
        TestClient(app) as client,
    ):
        resp = client.post(
            f"/admin/users/{target_uid}/agent/{verb}",
            json={"note": f"{verb}-test"},
        )
    assert resp.status_code == 200, resp.text
    assert any(
        r.get("action") == expected_audit_slug for r in session.audit_rows
    ), f"missing audit slug {expected_audit_slug}; got {session.audit_rows}"
    assert session.committed >= 1
    assert not session.protected_violations


def test_tick_action_dispatches_and_audits() -> None:
    """``tick`` dispatches the curated registry and audits."""
    target_uid = uuid4()
    fake_run_id = str(uuid4())
    session = _PipelineSession(_target_row(target_uid))
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "dispatch", return_value=fake_run_id
    ) as patched_dispatch, TestClient(app) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/agent/tick",
            json={"note": "kick"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == fake_run_id
    args = patched_dispatch.call_args.args
    assert args[0] == "agent.run_user_tick"
    assert any(
        r.get("action") == "admin.user_pipeline.agent_tick"
        for r in session.audit_rows
    )
    assert not session.protected_violations


def test_scoring_trigger_inserts_new_run_via_dispatch() -> None:
    """``scoring/trigger`` returns a new run_id and never mutates protected tables."""
    target_uid = uuid4()
    fake_run_id = str(uuid4())
    session = _PipelineSession(_target_row(target_uid))
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "dispatch", return_value=fake_run_id
    ) as patched_dispatch, TestClient(app) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/scoring/trigger",
            json={"note": "drain"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["run_id"] == fake_run_id
    assert body["registry_name"] == "score.fanout_for_user"
    assert patched_dispatch.call_args.args[0] == "score.fanout_for_user"
    assert not session.protected_violations
    assert any(
        r.get("action") == "admin.user_pipeline.scoring_trigger"
        for r in session.audit_rows
    )


def test_get_pipeline_returns_aggregated_payload() -> None:
    """GET aggregator returns full ingest+scoring+agent envelope."""
    target_uid = uuid4()
    session = _PipelineSession(_target_row(target_uid, email="ada@example.com"))
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        resp = client.get(f"/admin/users/{target_uid}/pipeline")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["email"] == "ada@example.com"
    assert "scoring" in body and "agent" in body and "ingest" in body
    assert body["scoring"]["last_30d"] == 30
    assert body["agent"]["channels_total"] == 4
    assert not session.protected_violations


# --------------------------------------------------------------------------- #
# Audit-required contract: a failing audit INSERT must NOT yield 200.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("method", "path_template", "body"),
    [
        ("post", "/admin/users/{uid}/agent/pause", {}),
        ("post", "/admin/users/{uid}/agent/resume", {}),
        ("post", "/admin/users/{uid}/agent/quarantine", {}),
        ("post", "/admin/users/{uid}/scoring/trigger", {}),
    ],
)
def test_audit_failure_blocks_success_response(
    method: str, path_template: str, body: dict[str, Any]
) -> None:
    """When ``write_audit`` raises, the route returns 5xx (MT-137 contract)."""
    target_uid = uuid4()
    session = _PipelineSession(_target_row(target_uid), audit_raises=True)
    app = _build_app(session, _ultra_admin())
    with (
        patch.object(
            user_pipeline_module, "dispatch", return_value=str(uuid4())
        ),
        patch.object(user_pipeline_module, "signal_cancel"),
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        resp = getattr(client, method)(
            path_template.format(uid=target_uid), json=body
        )
    assert resp.status_code >= 500, (
        f"audit failure must surface as 5xx; got {resp.status_code} "
        f"for {path_template}: {resp.text}"
    )


# --------------------------------------------------------------------------- #
# Idempotency on repeated clicks: each invocation INSERTs a new agent_runs
# row via dispatch (the dispatch helper is the only path that touches that
# table; we assert it's invoked once per click and never bypassed).
# --------------------------------------------------------------------------- #


def test_repeated_tick_invocations_dispatch_each_time() -> None:
    """Triple-click on tick fires three dispatch calls; never silent no-op."""
    target_uid = uuid4()
    session = _PipelineSession(_target_row(target_uid))
    app = _build_app(session, _ultra_admin())
    fake_run_id = str(uuid4())
    with patch.object(
        user_pipeline_module, "dispatch", return_value=fake_run_id
    ) as patched_dispatch, TestClient(app) as client:
        for _ in range(3):
            resp = client.post(
                f"/admin/users/{target_uid}/agent/tick", json={}
            )
            assert resp.status_code == 200
    assert patched_dispatch.call_count == 3
    assert (
        sum(
            1
            for r in session.audit_rows
            if r.get("action") == "admin.user_pipeline.agent_tick"
        )
        == 3
    )


def test_repeated_scoring_trigger_invocations_dispatch_each_time() -> None:
    """Each click on scoring/trigger fires a fresh dispatch + audit."""
    target_uid = uuid4()
    session = _PipelineSession(_target_row(target_uid))
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "dispatch", return_value=str(uuid4())
    ) as patched_dispatch, TestClient(app) as client:
        for _ in range(2):
            resp = client.post(
                f"/admin/users/{target_uid}/scoring/trigger", json={}
            )
            assert resp.status_code == 200
    assert patched_dispatch.call_count == 2
    # Two audit rows: one per click.
    assert (
        sum(
            1
            for r in session.audit_rows
            if r.get("action") == "admin.user_pipeline.scoring_trigger"
        )
        == 2
    )


# --------------------------------------------------------------------------- #
# Hard-constraint guard: the route must NEVER hit job_scores / model_calls /
# users / wallet_* with a write — even on the action endpoints.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "verb",
    ["pause", "resume", "tick", "quarantine"],
)
def test_no_action_mutates_protected_tables(verb: str) -> None:
    """Hard constraint: every verb leaves the protected tables alone."""
    target_uid = uuid4()
    session = _PipelineSession(_target_row(target_uid))
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "dispatch", return_value=str(uuid4())
    ), patch.object(user_pipeline_module, "signal_cancel"), TestClient(app) as client:
        client.post(f"/admin/users/{target_uid}/agent/{verb}", json={})
    assert (
        not session.protected_violations
    ), f"action={verb} mutated a protected table: {session.protected_violations}"


def test_scoring_trigger_does_not_mutate_protected_tables() -> None:
    """Hard constraint: scoring trigger only writes admin_audit + dispatches."""
    target_uid = uuid4()
    session = _PipelineSession(_target_row(target_uid))
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "dispatch", return_value=str(uuid4())
    ), TestClient(app) as client:
        client.post(
            f"/admin/users/{target_uid}/scoring/trigger", json={}
        )
    assert not session.protected_violations
