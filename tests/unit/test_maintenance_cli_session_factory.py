"""MT-156 — `python -m core.maintenance.run` MUST use the BYPASSRLS factory.

Pre-fix the CLI imported ``get_session`` (RLS-gated). Operators ran
``python -m core.maintenance.run retention_sweep`` to verify the cron
worked, saw ``rows_touched=0``, and concluded "no work to do". The
truth: every row the operator did not own was hidden by RLS, and the
real backlog kept rotting. This test asserts that ``_amain`` calls
``with_advisory_lock`` with ``get_maintenance_session`` (the
BYPASSRLS factory), NOT ``get_session``.
"""

from __future__ import annotations

from typing import Any

import pytest

# excluded-pending-rewrite: the CLI resolved jobs through the removed
# maintenance scheduler; these tests are skipped until a rewrite.
pytestmark = pytest.mark.skip(
    reason="excluded-pending-rewrite: maintenance scheduler removed",
)


async def test_amain_passes_maintenance_session_to_advisory_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The factory threaded into ``with_advisory_lock`` is the BYPASSRLS one."""
    from core.maintenance import run as run_mod

    captured: dict[str, Any] = {}

    # Stub get_maintenance_session so we record its identity AND can
    # short-circuit the connecting-role probe + the body call.
    class _ProbeRow:
        def scalar(self) -> str:
            return "supabase_admin"

    class _ProbeSession:
        async def __aenter__(self) -> _ProbeSession:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def execute(self, *_a: object, **_k: object) -> _ProbeRow:
            return _ProbeRow()

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    def _fake_get_maintenance_session() -> _ProbeSession:
        return _ProbeSession()

    # Force the deferred imports inside ``_amain`` to resolve to our stub.
    import core.db.engine as engine_mod

    monkeypatch.setattr(
        engine_mod,
        "get_maintenance_session",
        _fake_get_maintenance_session,
    )
    monkeypatch.setattr(
        engine_mod,
        "get_session",
        lambda: pytest.fail("MT-156 regression: CLI used get_session"),
    )

    async def _fake_advisory_lock(
        session_factory: Any,
        spec: Any,
        **kwargs: Any,
    ) -> int:
        captured["factory"] = session_factory
        captured["spec_name"] = spec.name
        captured["kwargs"] = kwargs
        return 5  # rows_touched stand-in

    monkeypatch.setattr(run_mod, "with_advisory_lock", _fake_advisory_lock)

    spec = run_mod._find_spec("retention_sweep")
    rc = await run_mod._amain(spec)

    assert rc == 0
    assert captured["factory"] is _fake_get_maintenance_session, (
        "MT-156: _amain must pass get_maintenance_session (BYPASSRLS) "
        "to with_advisory_lock — got a different factory."
    )
    assert captured["spec_name"] == "retention_sweep"


async def test_amain_returns_one_when_engine_refuses_runtime_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ``get_maintenance_engine`` raises (MT-151 guard fires), exit 1."""
    from core.maintenance import run as run_mod

    class _RaisingSession:
        async def __aenter__(self) -> _RaisingSession:
            raise RuntimeError(
                "MT-151: maintenance engine connected as runtime role",
            )

        async def __aexit__(self, *_: object) -> None:
            return None

    def _bad_factory() -> _RaisingSession:
        return _RaisingSession()

    import core.db.engine as engine_mod

    monkeypatch.setattr(
        engine_mod,
        "get_maintenance_session",
        _bad_factory,
    )

    async def _should_never_run(*_a: object, **_k: object) -> int:
        pytest.fail("CLI must short-circuit before with_advisory_lock")
        return 0

    monkeypatch.setattr(run_mod, "with_advisory_lock", _should_never_run)

    spec = run_mod._find_spec("retention_sweep")
    rc = await run_mod._amain(spec)
    assert rc == 1
