"""Unit tests for the dispatch helper (MT-11).

The plan + cap gates live in :mod:`api.deps.plans` (MT-08) and run as
FastAPI ``Depends(...)`` factories on the route. ``core.runners.dispatch``
is the post-gate hop: it validates the registry name, checks idempotency
for singleton jobs, inserts the ``agent_runs`` row, then enqueues.

These tests cover the dispatch-side guarantees without spinning up
Postgres or Redis — the SQL/RQ layer is monkey-patched at the boundary.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from core.runners.dispatch import DispatchError, dispatch


@contextmanager
def _patched_dispatch_layer(
    monkeypatch: pytest.MonkeyPatch,
    *,
    existing_run: UUID | None = None,
    enqueue_should_raise: bool = False,
) -> Any:
    """Replace the SQL + RQ touch points so unit tests stay pure-Python."""
    from core.runners import dispatch as mod

    inserts: list[dict[str, Any]] = []
    enqueues: list[dict[str, Any]] = []
    cleanups: list[str] = []

    class _FakeSession:
        def __enter__(self) -> _FakeSession:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, stmt: Any, params: dict[str, Any]) -> Any:
            sql = str(stmt).lower()
            result = MagicMock()
            if "insert into agent_runs" in sql:
                inserts.append(params)
                result.first = lambda: None
                return result
            if "update agent_runs set status = 'failed'" in sql:
                cleanups.append(params["id"])
                result.first = lambda: None
                return result
            # SELECT existing active run id
            if "select id from agent_runs" in sql:
                result.first = (
                    (lambda: (existing_run,)) if existing_run else (lambda: None)
                )
                return result
            result.first = lambda: None
            return result

        def commit(self) -> None:
            return None

    monkeypatch.setattr(mod, "_sync_engine", lambda: object())  # noqa: PLW0108

    def _session_factory(_engine: object) -> _FakeSession:
        return _FakeSession()

    monkeypatch.setattr(mod, "Session", _session_factory)

    fake_queue = MagicMock()
    if enqueue_should_raise:
        fake_queue.enqueue.side_effect = RuntimeError("redis flap")
    else:
        fake_queue.enqueue.side_effect = lambda fn, **kw: enqueues.append(
            {"fn": fn, **kw},
        )
    # MT-154: ``_make_rq_queue`` now takes the queue name (paid/free).
    monkeypatch.setattr(mod, "_make_rq_queue", lambda *_args, **_kw: fake_queue)
    # MT-154: short-circuit the plan lookup so unit tests skip Redis + DB
    # — both are monkeypatched away above, but the helper still resolves
    # ``Redis.from_url`` on import.
    monkeypatch.setattr(mod, "_lookup_plan", lambda _s, _u: "free")

    yield {"inserts": inserts, "enqueues": enqueues, "cleanups": cleanups}


def test_dispatch_rejects_unknown_registry_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``ValueError`` lands BEFORE any DB / RQ call."""

    with _patched_dispatch_layer(monkeypatch) as caught:
        with pytest.raises(ValueError, match="unknown job"):
            dispatch("os.system", uuid4())
        assert caught["inserts"] == []
        assert caught["enqueues"] == []


def test_dispatch_happy_path_inserts_row_and_enqueues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Successful dispatch persists a ``queued`` row + a single enqueue."""

    user_id = uuid4()
    with _patched_dispatch_layer(monkeypatch) as caught:
        run_id = dispatch("agent.run_user_tick", user_id)
    assert UUID(run_id)  # well-formed
    assert len(caught["inserts"]) == 1
    assert caught["inserts"][0]["uid"] == str(user_id)
    assert caught["inserts"][0]["name"] == "agent.run_user_tick"
    assert len(caught["enqueues"]) == 1
    assert caught["enqueues"][0]["job_id"] == run_id
    # Forwarded kwargs match the runner's signature.
    fwd = caught["enqueues"][0]["kwargs"]
    assert fwd["user_id"] == str(user_id)
    assert fwd["run_id"] == run_id
    assert fwd["args"] == {}


def test_dispatch_singleton_idempotency_returns_existing_run_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second ``agent.run_user_tick`` call returns the existing run id."""

    user_id = uuid4()
    existing = uuid4()
    with _patched_dispatch_layer(
        monkeypatch,
        existing_run=existing,
    ) as caught:
        run_id = dispatch("agent.run_user_tick", user_id)
    assert run_id == str(existing)
    # NO insert and NO enqueue — pure idempotent short-circuit.
    assert caught["inserts"] == []
    assert caught["enqueues"] == []


def test_dispatch_non_singleton_allows_concurrent_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-singleton names ignore the existing-run check."""

    user_id = uuid4()
    existing = uuid4()  # would short-circuit IF it were a singleton
    with _patched_dispatch_layer(
        monkeypatch,
        existing_run=existing,
    ) as caught:
        run_id = dispatch("score.fanout_for_user", user_id)
    assert UUID(run_id)
    # Always inserts + enqueues — concurrent fan-outs are explicitly OK.
    assert len(caught["inserts"]) == 1
    assert len(caught["enqueues"]) == 1


def test_dispatch_rolls_run_to_failed_on_enqueue_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Redis flap during enqueue marks the row ``failed`` + raises."""

    user_id = uuid4()
    with (
        _patched_dispatch_layer(
            monkeypatch,
            enqueue_should_raise=True,
        ) as caught,
        pytest.raises(DispatchError),
    ):
        dispatch("agent.run_user_tick", user_id)
    # Insert landed; cleanup ran.
    assert len(caught["inserts"]) == 1
    assert len(caught["cleanups"]) == 1
    assert caught["cleanups"][0] == caught["inserts"][0]["id"]
