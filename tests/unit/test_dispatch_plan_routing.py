"""MT-154 — dispatch routes by plan onto paid/free queues.

The two-queue model is the single non-negotiable assertion: a Plus / Pro
user must land on ``hireex-paid``; everyone else (Free, unknown,
malformed) must land on ``hireex-free``. The worker is configured with
``Worker([paid, free])`` so paid drains first.

These tests are pure-Python: the SQL + Redis touch points are
monkey-patched at the module boundary so the suite has no external
service dependency.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from core.runners.dispatch import (
    FREE_QUEUE_NAME,
    PAID_QUEUE_NAME,
    QUEUES_BY_PRIORITY,
    _resolve_queue,
    dispatch,
)


def test_resolve_queue_paid_for_plus_and_pro() -> None:
    """Plus and Pro both land on the paid queue — same wire as the worker order."""
    assert _resolve_queue("plus") == PAID_QUEUE_NAME
    assert _resolve_queue("pro") == PAID_QUEUE_NAME


def test_resolve_queue_free_for_everyone_else() -> None:
    """Free, unknown, blank — all collapse to the free queue (fail-closed)."""
    for plan in ("free", "", "unknown", "trial", "FREE", "Plus"):
        assert _resolve_queue(plan) == FREE_QUEUE_NAME, plan


def test_queues_by_priority_paid_first() -> None:
    """The worker MUST receive ``[paid, free]`` so paid drains first."""
    assert QUEUES_BY_PRIORITY == (PAID_QUEUE_NAME, FREE_QUEUE_NAME)


@contextmanager
def _patched_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    *,
    plan: str,
) -> Any:
    """Stub the SQL + RQ surface and pin a plan slug for ``_lookup_plan``."""
    from core.runners import dispatch as mod

    inserts: list[dict[str, Any]] = []
    enqueues: list[dict[str, Any]] = []
    queues_made: list[str] = []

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

        def commit(self) -> None:
            return None

    monkeypatch.setattr(mod, "_sync_engine", object)
    monkeypatch.setattr(mod, "Session", lambda _engine: _FakeSession())
    monkeypatch.setattr(mod, "_lookup_plan", lambda _s, _u: plan)

    fake_queue = MagicMock()
    fake_queue.enqueue.side_effect = lambda fn, **kw: enqueues.append(
        {"fn": fn, **kw},
    )

    def _factory(name: str = FREE_QUEUE_NAME) -> Any:
        queues_made.append(name)
        return fake_queue

    monkeypatch.setattr(mod, "_make_rq_queue", _factory)

    yield {
        "inserts": inserts,
        "enqueues": enqueues,
        "queues_made": queues_made,
    }


def test_dispatch_paid_user_lands_on_paid_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Pro user's job is enqueued on ``hireex-paid``, 4-hour timeout."""
    user_id = uuid4()
    with _patched_dispatch(monkeypatch, plan="pro") as caught:
        run_id = dispatch("agent.run_user_tick", user_id)
    assert UUID(run_id)
    assert caught["queues_made"] == [PAID_QUEUE_NAME]
    assert len(caught["enqueues"]) == 1
    # Paid plans get the 4-hour ceiling, not the 30-minute free cap.
    assert caught["enqueues"][0]["job_timeout"] == 14400


def test_dispatch_plus_user_lands_on_paid_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plus tier shares the paid queue with Pro."""
    with _patched_dispatch(monkeypatch, plan="plus") as caught:
        dispatch("agent.run_user_tick", uuid4())
    assert caught["queues_made"] == [PAID_QUEUE_NAME]


def test_dispatch_free_user_lands_on_free_queue_with_30m_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Free user enqueues on ``hireex-free`` with 1800 s job timeout."""
    user_id = uuid4()
    with _patched_dispatch(monkeypatch, plan="free") as caught:
        run_id = dispatch("agent.run_user_tick", user_id)
    assert UUID(run_id)
    assert caught["queues_made"] == [FREE_QUEUE_NAME]
    assert len(caught["enqueues"]) == 1
    assert caught["enqueues"][0]["job_timeout"] == 1800


def test_dispatch_unknown_plan_falls_to_free_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing / malformed plan column never grants paid priority."""
    with _patched_dispatch(monkeypatch, plan="") as caught:
        dispatch("agent.run_user_tick", uuid4())
    assert caught["queues_made"] == [FREE_QUEUE_NAME]
