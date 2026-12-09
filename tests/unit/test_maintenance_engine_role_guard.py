"""MT-151 — get_maintenance_engine MUST refuse the RLS-gated runtime role.

When ``HIREEX_DATABASE__MAINTENANCE_URL`` is unset, ``resolved_maintenance_url``
falls back to the runtime DSN. In prod that DSN connects as
``app_user_login`` (RLS-gated). Pre-fix the engine cached cleanly,
the maintenance scheduler ran, every cron query passed through RLS
policies that need ``app.current_user_id``, and the entire suite saw
zero rows for weeks. This test asserts the boot-time probe raises
loudly instead of silently caching the wrong engine.
"""

from __future__ import annotations

from typing import Any

import pytest


def _patch_engine_creation(
    monkeypatch: pytest.MonkeyPatch,
    *,
    role: str,
) -> dict[str, Any]:
    """Replace ``create_async_engine`` with a stub that returns a fake engine
    whose connect-probe yields ``role``. Returns a dict of side-effect probes."""
    from core.db import engine as mod

    state: dict[str, Any] = {"disposed": False, "role_query_count": 0}

    class _ProbeResult:
        def scalar(self) -> str:
            state["role_query_count"] += 1
            return role

    class _Connection:
        async def __aenter__(self) -> _Connection:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def execute(self, *_a: object, **_k: object) -> _ProbeResult:
            return _ProbeResult()

    class _FakeEngine:
        def connect(self) -> _Connection:
            return _Connection()

        async def dispose(self) -> None:
            state["disposed"] = True

    monkeypatch.setattr(
        mod,
        "create_async_engine",
        lambda *_a, **_k: _FakeEngine(),
    )

    # Reset the per-loop cache so each test boots a fresh engine.
    mod._maintenance_engines.clear()  # type: ignore[attr-defined]

    # ``get_settings_for_user`` is heavy; stub to a tiny shape carrying
    # the resolved DSN + the echo / pool fields the engine expects.
    class _DBStub:
        echo = False
        pool_size = 5
        max_overflow = 10

        def resolved_maintenance_url(self) -> str:
            return "postgresql+asyncpg://stub@db:5432/hireex"

    class _Settings:
        database = _DBStub()

    monkeypatch.setattr(
        mod,
        "get_settings_for_user",
        lambda _uid: _Settings(),
    )
    monkeypatch.setattr(mod, "_default_user_id", lambda: "stub")
    return state


async def test_maintenance_engine_refuses_runtime_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Connecting as ``app_user_login`` must raise + dispose the engine."""
    state = _patch_engine_creation(monkeypatch, role="app_user_login")

    from core.db.engine import get_maintenance_engine

    with pytest.raises(RuntimeError, match="MT-151"):
        await get_maintenance_engine()

    # The engine MUST be disposed on rejection so we don't leak the
    # asyncpg connection pool.
    assert state["disposed"] is True


async def test_maintenance_engine_accepts_bypass_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Connecting as ``supabase_admin`` (BYPASSRLS) is the happy path."""
    state = _patch_engine_creation(monkeypatch, role="supabase_admin")

    from core.db.engine import get_maintenance_engine

    engine = await get_maintenance_engine()
    assert engine is not None
    assert state["disposed"] is False
    assert state["role_query_count"] == 1


async def test_maintenance_engine_accepts_app_admin_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``app_admin`` is the alternative BYPASSRLS role; also accepted."""
    state = _patch_engine_creation(monkeypatch, role="app_admin")

    from core.db.engine import get_maintenance_engine

    engine = await get_maintenance_engine()
    assert engine is not None
    assert state["disposed"] is False
