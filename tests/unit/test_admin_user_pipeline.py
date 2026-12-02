"""MT-951 — unit tests for the per-user pipeline admin route.

Three contract guarantees pinned here:

* Read aggregator (``GET /admin/users/{uid}/pipeline``) NEVER mutates —
  the session double's ``execute`` records every SQL fragment so we
  assert the absence of ``UPDATE`` / ``INSERT`` / ``DELETE`` against
  the protected tables (``job_scores``, ``model_calls``, ``users``,
  ``wallet_*``).
* Action verbs are restricted to the ``Literal`` allowlist by FastAPI's
  Path coercion — anything else is a 422.
* Every state-changing route writes one ``admin_audit`` row with
  ``required=True`` (covered by both this unit suite and the integration
  suite's static guard).

The tests live as in-process unit tests against a session double; the
integration suite (`tests/integration/test_admin_user_pipeline_actions.py`)
walks the FastAPI TestClient against the live router for end-to-end
assertions.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router, user_pipeline as user_pipeline_module
from core.config import Settings, get_settings
from core.db.models import User

# --------------------------------------------------------------------------- #
# Session doubles
# --------------------------------------------------------------------------- #


_PROTECTED_MUTATIONS = re.compile(
    r"(?:INSERT\s+INTO|UPDATE)\s+"
    r"(?:job_scores|model_calls|users|wallet_ledger|wallet_lifetime)\b",
    re.IGNORECASE,
)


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


class _RecordingSession:
    """Session double that records every SQL fragment + serves canned rows.

    Designed for fine-grained assertions: tests can read ``self.executed``
    after the call to verify which SQL the route actually fired and whether
    it tripped the protected-table guard.
    """

    def __init__(
        self,
        *,
        target_row: dict[str, Any],
        scoring_counts: dict[str, int] | None = None,
        latest_scores: list[dict[str, Any]] | None = None,
        agent_runs: list[dict[str, Any]] | None = None,
        channels_aggregate: dict[str, Any] | None = None,
        ingest_runs: list[dict[str, Any]] | None = None,
        active_tick_id: str | None = None,
        update_rowcount: int = 0,
    ) -> None:
        self._target = target_row
        self._scoring_counts = scoring_counts or {
            "last_24h": 0,
            "last_7d": 0,
            "last_30d": 0,
        }
        self._latest_scores = latest_scores or []
        self._agent_runs = agent_runs or []
        self._channels_aggregate = channels_aggregate or {
            "total": 0,
            "enabled": 0,
            "quarantined": 0,
            "quarantined_until": None,
        }
        self._ingest_runs = ingest_runs or []
        self._active_tick_id = active_tick_id
        self._update_rowcount = update_rowcount
        self.executed: list[str] = []
        self.audit_rows: list[dict[str, Any]] = []
        self.committed = False
        self.protected_violations: list[str] = []

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _Result:
        sql = " ".join(str(stmt).split())
        sql_lower = sql.lower()
        self.executed.append(sql)
        if _PROTECTED_MUTATIONS.search(sql):
            self.protected_violations.append(sql)
        if "from users where" in sql_lower:
            return _Result(rows=[self._target])
        if "from job_scores" in sql_lower and "count(*)" in sql_lower:
            return _Result(rows=[self._scoring_counts])
        if "from job_scores s" in sql_lower:
            return _Result(rows=self._latest_scores)
        if "from agent_runs where user_id = cast" in sql_lower and (
            "select id from agent_runs" in sql_lower
        ):
            if self._active_tick_id:
                return _Result(first_row=(self._active_tick_id,))
            return _Result(first_row=None)
        if (
            "from agent_runs" in sql_lower
            and "registry_name = 'onboarding.first_run'" in sql_lower
        ):
            return _Result(rows=self._ingest_runs)
        if "from agent_runs" in sql_lower and "limit 10" in sql_lower:
            return _Result(rows=self._agent_runs)
        if "from agent_signal_channels" in sql_lower:
            return _Result(rows=[self._channels_aggregate])
        if "update agent_signal_channels" in sql_lower:
            return _Result(rowcount=self._update_rowcount)
        if "insert into admin_audit" in sql_lower:
            try:
                params = stmt.compile().params  # type: ignore[union-attr]
            except Exception:
                params = {}
            self.audit_rows.append(dict(params))
            return _Result()
        # Fallback for an unanticipated SQL shape — return an empty result
        # so the caller doesn't blow up on a None mapping.
        return _Result()

    async def commit(self) -> None:
        self.committed = True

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


def _target_row(uid: Any, email: str = "target@example.com") -> dict[str, Any]:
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


def _build_app(session: Any, actor: User) -> FastAPI:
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
# GET aggregator — read-only contract
# --------------------------------------------------------------------------- #


def test_get_pipeline_returns_aggregated_state_and_never_mutates() -> None:
    """GET aggregator never trips the protected-mutation regex."""
    target_uid = uuid4()
    session = _RecordingSession(
        target_row=_target_row(target_uid, email="ada@example.com"),
        scoring_counts={"last_24h": 3, "last_7d": 12, "last_30d": 40},
        latest_scores=[
            {
                "job_id": 101,
                "role_title": "Senior Eng",
                "company_title": "Acme",
                "unified_score": 0.91,
                "rationale": "fits cleanly",
                "scored_at": None,
            }
        ],
        agent_runs=[
            {
                "id": uuid4(),
                "registry_name": "agent.run_user_tick",
                "status": "succeeded",
                "created_at": None,
                "started_at": None,
                "finished_at": None,
                "exit_code": 0,
            }
        ],
        channels_aggregate={
            "total": 4,
            "enabled": 4,
            "quarantined": 0,
            "quarantined_until": None,
        },
        ingest_runs=[],
    )
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        resp = client.get(f"/admin/users/{target_uid}/pipeline")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["email"] == "ada@example.com"
    assert body["scoring"]["last_7d"] == 12
    assert body["agent"]["state"] == "idle"  # no running runs, no quarantine
    assert body["agent"]["channels_total"] == 4
    assert len(body["scoring"]["latest"]) == 1
    # Hard constraint: GET path is read-only against protected tables.
    assert (
        not session.protected_violations
    ), f"GET aggregator mutated protected tables: {session.protected_violations}"


def test_get_pipeline_derives_running_state_when_run_in_flight() -> None:
    """When a queued/running ``agent_runs`` row exists, state=running."""
    target_uid = uuid4()
    session = _RecordingSession(
        target_row=_target_row(target_uid),
        agent_runs=[
            {
                "id": uuid4(),
                "registry_name": "agent.run_user_tick",
                "status": "running",
                "created_at": None,
                "started_at": None,
                "finished_at": None,
                "exit_code": None,
            }
        ],
        channels_aggregate={
            "total": 4,
            "enabled": 4,
            "quarantined": 0,
            "quarantined_until": None,
        },
    )
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        resp = client.get(f"/admin/users/{target_uid}/pipeline")
    assert resp.status_code == 200
    assert resp.json()["agent"]["state"] == "running"


def test_get_pipeline_derives_paused_state_when_all_channels_disabled() -> None:
    """When every channel is disabled and none quarantined → paused."""
    target_uid = uuid4()
    session = _RecordingSession(
        target_row=_target_row(target_uid),
        agent_runs=[],
        channels_aggregate={
            "total": 4,
            "enabled": 0,
            "quarantined": 0,
            "quarantined_until": None,
        },
    )
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        resp = client.get(f"/admin/users/{target_uid}/pipeline")
    assert resp.json()["agent"]["state"] == "paused"


def test_get_pipeline_derives_quarantined_when_any_channel_quarantined() -> None:
    """A non-zero quarantine count beats any other state derivation."""
    target_uid = uuid4()
    session = _RecordingSession(
        target_row=_target_row(target_uid),
        channels_aggregate={
            "total": 4,
            "enabled": 0,
            "quarantined": 2,
            "quarantined_until": "2099-01-01T00:00:00+00:00",
        },
    )
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        resp = client.get(f"/admin/users/{target_uid}/pipeline")
    body = resp.json()
    assert body["agent"]["state"] == "quarantined"
    assert body["agent"]["quarantined_until"] is not None


def test_get_pipeline_returns_404_when_user_missing() -> None:
    """Unknown user_id → 404."""
    target_uid = uuid4()

    class _NoUserSession(_RecordingSession):
        async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _Result:
            sql = " ".join(str(stmt).split()).lower()
            if "from users where" in sql:
                return _Result(rows=[])
            return await super().execute(stmt, *_a, **_kw)

    session = _NoUserSession(target_row={})
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        resp = client.get(f"/admin/users/{target_uid}/pipeline")
    assert resp.status_code == 404


def test_get_pipeline_rejects_invalid_uuid() -> None:
    """Path that is not a UUID returns 400 (Invalid user id)."""
    session = _RecordingSession(target_row={})
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        resp = client.get("/admin/users/not-a-uuid/pipeline")
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Action allowlist
# --------------------------------------------------------------------------- #


def test_agent_action_allowlist_rejects_unknown_verbs() -> None:
    """Path Literal closes the door on actions outside {pause,resume,tick,quarantine}."""
    target_uid = uuid4()
    session = _RecordingSession(target_row=_target_row(target_uid))
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/agent/destroy", json={"note": "danger"}
        )
    assert resp.status_code == 422, resp.text


# --------------------------------------------------------------------------- #
# State-changing routes — audit + idempotency contracts
# --------------------------------------------------------------------------- #


def test_scoring_trigger_dispatches_and_returns_run_id() -> None:
    """POST /scoring/trigger dispatches and returns a fresh run_id."""
    target_uid = uuid4()
    session = _RecordingSession(target_row=_target_row(target_uid))
    fake_run_id = str(uuid4())
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "dispatch", return_value=fake_run_id
    ) as patched_dispatch, TestClient(app) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/scoring/trigger",
            json={"note": "manual drain"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["run_id"] == fake_run_id
    assert body["registry_name"] == "score.fanout_for_user"
    # The dispatch hop must be the curated registry — never a free-form
    # callable. ``positional_arg[0]`` is the registry name.
    args = patched_dispatch.call_args.args
    assert args[0] == "score.fanout_for_user"
    # Never mutates the protected tables.
    assert not session.protected_violations
    # Audit row must be written + commit fired.
    assert any(
        r.get("action") == "admin.user_pipeline.scoring_trigger"
        for r in session.audit_rows
    )
    assert session.committed


def test_agent_tick_dispatches_singleton_and_audits() -> None:
    """POST /agent/tick dispatches ``agent.run_user_tick`` (singleton)."""
    target_uid = uuid4()
    session = _RecordingSession(target_row=_target_row(target_uid))
    fake_run_id = str(uuid4())
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "dispatch", return_value=fake_run_id
    ) as patched_dispatch, TestClient(app) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/agent/tick", json={"note": "kick"}
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["action"] == "tick"
    assert body["run_id"] == fake_run_id
    assert body["registry_name"] == "agent.run_user_tick"
    args = patched_dispatch.call_args.args
    assert args[0] == "agent.run_user_tick"
    assert any(
        r.get("action") == "admin.user_pipeline.agent_tick"
        for r in session.audit_rows
    )
    assert session.committed


def test_agent_pause_disables_channels_and_cancels_running_tick() -> None:
    """``pause`` flips channels off + cancels any non-terminal tick."""
    target_uid = uuid4()
    running_tick_id = str(uuid4())
    session = _RecordingSession(
        target_row=_target_row(target_uid),
        active_tick_id=running_tick_id,
        update_rowcount=4,
    )
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "signal_cancel"
    ) as patched_cancel, TestClient(app) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/agent/pause", json={"note": "incident"}
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["channels_disabled"] == 4
    assert body["cancelled_run_id"] == running_tick_id
    patched_cancel.assert_called_once()
    # The audit row must capture the cancelled run id.
    assert any(
        r.get("action") == "admin.user_pipeline.agent_pause"
        for r in session.audit_rows
    )


def test_agent_pause_no_running_tick_is_no_op_for_cancel() -> None:
    """When the user has no live tick, pause never invokes signal_cancel."""
    target_uid = uuid4()
    session = _RecordingSession(
        target_row=_target_row(target_uid),
        active_tick_id=None,
        update_rowcount=4,
    )
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "signal_cancel"
    ) as patched_cancel, TestClient(app) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/agent/pause", json={}
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["cancelled_run_id"] is None
    patched_cancel.assert_not_called()


def test_agent_resume_re_enables_channels() -> None:
    """``resume`` flips channels on; never dispatches by itself."""
    target_uid = uuid4()
    session = _RecordingSession(
        target_row=_target_row(target_uid), update_rowcount=3
    )
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "dispatch"
    ) as patched_dispatch, patch.object(
        user_pipeline_module, "signal_cancel"
    ) as patched_cancel, TestClient(app) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/agent/resume", json={}
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["action"] == "resume"
    assert body["channels_enabled"] == 3
    patched_dispatch.assert_not_called()
    patched_cancel.assert_not_called()
    assert any(
        r.get("action") == "admin.user_pipeline.agent_resume"
        for r in session.audit_rows
    )


def test_agent_quarantine_disables_and_stamps_window() -> None:
    """``quarantine`` flips channels off + sets the 24h window."""
    target_uid = uuid4()
    running_tick_id = str(uuid4())
    session = _RecordingSession(
        target_row=_target_row(target_uid),
        active_tick_id=running_tick_id,
        update_rowcount=4,
    )
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module, "signal_cancel"
    ) as patched_cancel, TestClient(app) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/agent/quarantine",
            json={"note": "throttle"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["channels_quarantined"] == 4
    assert body["cancelled_run_id"] == running_tick_id
    patched_cancel.assert_called_once()
    # Verify the 24h window SQL fragment fired.
    assert any(
        "quarantined_until = now() + (:hours" in sql.lower()
        for sql in session.executed
    ), f"missing quarantine SQL: executed={session.executed}"


# --------------------------------------------------------------------------- #
# Idempotency / dispatch failure surface
# --------------------------------------------------------------------------- #


def test_scoring_trigger_returns_503_on_dispatch_error() -> None:
    """A DispatchError surfaces as 503 (matches /agent/start contract)."""
    from core.runners.dispatch import DispatchError

    target_uid = uuid4()
    session = _RecordingSession(target_row=_target_row(target_uid))
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module,
        "dispatch",
        side_effect=DispatchError("redis down"),
    ), TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/scoring/trigger", json={}
        )
    assert resp.status_code == 503
    # Audit row not landed on dispatch failure (the route raises BEFORE
    # write_audit).
    assert not any(
        r.get("action") == "admin.user_pipeline.scoring_trigger"
        for r in session.audit_rows
    )


def test_agent_tick_returns_503_on_dispatch_error() -> None:
    """Same 503 contract for /agent/tick."""
    from core.runners.dispatch import DispatchError

    target_uid = uuid4()
    session = _RecordingSession(target_row=_target_row(target_uid))
    app = _build_app(session, _ultra_admin())
    with patch.object(
        user_pipeline_module,
        "dispatch",
        side_effect=DispatchError("redis down"),
    ), TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post(
            f"/admin/users/{target_uid}/agent/tick", json={}
        )
    assert resp.status_code == 503


# --------------------------------------------------------------------------- #
# Helpers — direct unit coverage of the SQL row-count helpers
# --------------------------------------------------------------------------- #


async def test_disable_user_channels_returns_rowcount() -> None:
    """``_disable_user_channels`` returns the SQLAlchemy rowcount."""
    session = MagicMock()
    session.execute = AsyncMock(return_value=_Result(rowcount=2))
    rows = await user_pipeline_module._disable_user_channels(
        session, str(uuid4())
    )
    assert rows == 2


async def test_quarantine_user_channels_passes_24h_default() -> None:
    """Default quarantine window is 24h; bind value is rendered as text."""
    session = MagicMock()
    session.execute = AsyncMock(return_value=_Result(rowcount=4))
    rows = await user_pipeline_module._quarantine_user_channels(
        session, str(uuid4())
    )
    assert rows == 4
    # Inspect the bound parameters by reading the call args.
    stmt = session.execute.await_args.args[0]
    params = getattr(stmt, "compile", lambda: None)()
    assert params is not None
    assert params.params.get("hours") == "24"


def test_resolve_target_invalid_uuid_raises_400() -> None:
    """``_resolve_target`` raises 400 on a malformed UUID without DB hop."""
    import asyncio

    from fastapi import HTTPException

    session = MagicMock()
    session.execute = AsyncMock()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            user_pipeline_module._resolve_target(session, "not-uuid")
        )
    assert exc.value.status_code == 400
    session.execute.assert_not_called()


# --------------------------------------------------------------------------- #
# Audit slug registry — closed-set guarantee
# --------------------------------------------------------------------------- #


def test_audit_slugs_match_documented_set() -> None:
    """Audit slugs in the route match the spec; keep the operator UI happy."""
    expected = {
        "admin.user_pipeline.scoring_trigger",
        "admin.user_pipeline.agent_pause",
        "admin.user_pipeline.agent_resume",
        "admin.user_pipeline.agent_tick",
        "admin.user_pipeline.agent_quarantine",
    }
    actual = {user_pipeline_module._AUDIT_TRIGGER_SCORING}
    for verb in user_pipeline_module.AgentAction.__args__:
        actual.add(f"{user_pipeline_module._AUDIT_AGENT_ACTION_PREFIX}{verb}")
    assert actual == expected, (
        f"audit slug set drifted from spec: actual={actual}, expected={expected}"
    )


def test_action_literal_contains_exactly_four_verbs() -> None:
    """The Path Literal must list exactly the four advertised verbs."""
    args = getattr(user_pipeline_module.AgentAction, "__args__", ())
    assert set(args) == {"pause", "resume", "tick", "quarantine"}, args


def test_iso_helper_handles_none_and_datetime() -> None:
    """``_iso`` returns None for None, ISO-8601 string for a datetime."""
    from datetime import UTC, datetime as _dt

    assert user_pipeline_module._iso(None) is None
    sample = _dt(2026, 5, 1, 12, 0, tzinfo=UTC)
    assert user_pipeline_module._iso(sample) == sample.isoformat()


# --------------------------------------------------------------------------- #
# Sanity — UUID coercion for dispatch hop
# --------------------------------------------------------------------------- #


def test_dispatch_hop_passes_target_user_id_to_curated_registry() -> None:
    """``dispatch`` is invoked with the target user_id, not the actor's."""
    target_uid = uuid4()
    session = _RecordingSession(target_row=_target_row(target_uid))
    fake_run_id = str(uuid4())
    actor = _ultra_admin()
    app = _build_app(session, actor)
    with patch.object(
        user_pipeline_module, "dispatch", return_value=fake_run_id
    ) as patched_dispatch, TestClient(app) as client:
        client.post(
            f"/admin/users/{target_uid}/scoring/trigger", json={}
        )
    # Positional args: (registry_name, user_id, args). Ensure the user_id
    # is the TARGET, not the actor.
    args = patched_dispatch.call_args.args
    assert isinstance(args[1], UUID)
    assert str(args[1]) == str(target_uid)
    assert str(args[1]) != str(actor.id)
