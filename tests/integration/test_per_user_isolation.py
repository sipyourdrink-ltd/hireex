"""Integration test: per-user dispatch isolation (MT-11).

Two users dispatch a daemon at the same time; the cancel signal for
user A must not affect user B's run row.

Skipped when DB / Redis aren't up; the suite is locally-run per
``dev/coding_rules.md`` §Tests.
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(
    "HIREEX_TEST_DSN" not in os.environ,
    reason="Live Postgres required (set HIREEX_TEST_DSN).",
)


@pytest.mark.asyncio
async def test_cancel_signal_does_not_cross_user_boundary() -> None:
    """``signal_cancel(A)`` flips A's row but leaves B's row untouched."""
    from uuid import uuid4

    from sqlalchemy import text
    from sqlmodel import Session

    from core.runners import agent_runner
    from core.runners.dispatch import signal_cancel

    user_a = uuid4()
    user_b = uuid4()
    run_a = uuid4()
    run_b = uuid4()

    engine = agent_runner._sync_engine()
    with Session(engine) as session:
        for uid in (user_a, user_b):
            session.execute(
                text(
                    "INSERT INTO users (id, email, plan) "
                    "VALUES (:id, :email, 'pro') ON CONFLICT (id) DO NOTHING",
                ),
                {"id": str(uid), "email": f"{uid}@test.invalid"},
            )
        session.execute(
            text(
                "INSERT INTO agent_runs (id, user_id, registry_name, status) "
                "VALUES (:id, :uid, 'agent.run_user_tick', 'running')",
            ),
            {"id": str(run_a), "uid": str(user_a)},
        )
        session.execute(
            text(
                "INSERT INTO agent_runs (id, user_id, registry_name, status) "
                "VALUES (:id, :uid, 'agent.run_user_tick', 'running')",
            ),
            {"id": str(run_b), "uid": str(user_b)},
        )
        session.commit()

    signal_cancel(user_a, run_a)

    with Session(engine) as session:
        row_a = session.execute(
            text("SELECT cancel_signaled FROM agent_runs WHERE id = :id"),
            {"id": str(run_a)},
        ).first()
        row_b = session.execute(
            text("SELECT cancel_signaled FROM agent_runs WHERE id = :id"),
            {"id": str(run_b)},
        ).first()

    assert row_a is not None
    assert bool(row_a[0]) is True
    assert row_b is not None and bool(row_b[0]) is False, (
        "cancel for user A leaked into user B's run row — isolation broken"
    )
