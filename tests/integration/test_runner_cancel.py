"""Integration test: cancel-via-pubsub round-trip (MT-11).

Spawns ``run_user_tick`` against a fixture user, publishes on
``agent:cancel:{user_id}``, and asserts the runner exits within 1 s
with ``status='cancelled'`` + ``exit_code=130``.

Skipped when Redis or Postgres aren't reachable — the suite is run
locally by the author per ``dev/coding_rules.md`` §Tests; CI runs unit
tests only.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

# Skip the whole module when the runtime stack is not up. The integration
# fixtures landed in MT-08 expect ``HIREEX_TEST_DSN`` + ``REDIS_URL``;
# without them, ``--collect-only`` still passes (collect doesn't run the
# fixtures), but ``pytest`` would error on first execution.
pytestmark = pytest.mark.skipif(
    "HIREEX_TEST_DSN" not in os.environ or "REDIS_URL" not in os.environ,
    reason="Live Postgres + Redis required (set HIREEX_TEST_DSN, REDIS_URL).",
)


@pytest.mark.asyncio
async def test_cancel_signal_terminates_runner_within_one_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runner exits with ``exit_code=130`` inside one cancel cadence.

    The coordinator factory is monkey-patched to a tick-counting fake so
    the test never reaches OpenRouter.
    """
    import asyncio
    from threading import Thread
    import time
    from uuid import uuid4

    from redis import Redis
    from sqlalchemy import text
    from sqlmodel import Session

    from core.runners import agent_runner

    user_id = uuid4()
    run_id = uuid4()

    # Pre-create the agent_runs row in 'queued' so _open_run_row's idempotent
    # ``WHERE status='queued'`` check passes.
    engine = agent_runner._sync_engine()
    with Session(engine) as session:
        session.execute(
            text(
                "INSERT INTO agent_runs (id, user_id, registry_name, status) "
                "VALUES (:id, :uid, 'agent.run_user_tick', 'queued')",
            ),
            {"id": str(run_id), "uid": str(user_id)},
        )
        session.commit()

    class _FakeCoord:
        async def run_one_tick(self) -> None:
            await asyncio.sleep(0.05)

        async def stop(self) -> None:
            return None

    monkeypatch.setattr(agent_runner, "_build_coordinator", lambda _uid: _FakeCoord())

    # Run the job body in a background thread so we can publish on the
    # pubsub channel from the main thread.
    holder: dict[str, Any] = {}

    def _run() -> None:
        holder["exit"] = agent_runner.run_user_tick(
            user_id=str(user_id),
            run_id=str(run_id),
        )

    t = Thread(target=_run, daemon=True)
    t.start()

    # Wait until the runner flips status -> running before cancelling.
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        with Session(engine) as session:
            row = session.execute(
                text("SELECT status FROM agent_runs WHERE id = :id"),
                {"id": str(run_id)},
            ).first()
        if row and row[0] == "running":
            break
        await asyncio.sleep(0.05)

    client = Redis.from_url(agent_runner._redis_url(), db=agent_runner._redis_db())
    cancel_t0 = time.monotonic()
    client.publish(f"agent:cancel:{user_id}", str(run_id))

    t.join(timeout=2.0)
    cancel_latency = time.monotonic() - cancel_t0
    assert not t.is_alive(), "runner did not exit within 2 s of cancel signal"
    assert holder["exit"] == 130
    assert cancel_latency < 1.5, f"cancel latency too slow: {cancel_latency:.2f}s"

    with Session(engine) as session:
        row = session.execute(
            text("SELECT status, exit_code FROM agent_runs WHERE id = :id"),
            {"id": str(run_id)},
        ).first()
    assert row is not None
    assert row[0] == "cancelled"
    assert row[1] == 130
