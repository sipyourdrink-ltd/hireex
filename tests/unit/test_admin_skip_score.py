"""MT-806 — score flow MUST skip control-persona admins.

Three contract guarantees:

* :func:`flows.score._user_is_admin` returns ``True`` for both UUID-
  shaped and email-shaped admin identifiers, and ``False`` for plain
  tenant rows.
* :func:`flows.score.score_jobs` returns the empty totals
  ``{scored: 0, failed: 0}`` BEFORE any per-row work happens when the
  resolved actor is an admin — no backend, no profile load, no SQL
  helpers fire.
* The ``OpenRouterBackend`` ctor is NEVER reached on the admin-skip
  path. Pre-MT-806 the flow built the backend, loaded the synthetic
  admin profile, and either no-op'd on an empty queue or fired a
  paid LLM call against the master OpenRouter key — both outcomes
  were waste.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from flows import score as score_module


@pytest.fixture(autouse=True)
def _silence_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the prefect-shim logger with a stdlib instance."""
    import logging as _logging

    monkeypatch.setattr(
        score_module,
        "get_run_logger",
        lambda: _logging.getLogger("t"),
    )


class _SessionCtx:
    def __init__(self, session: Any) -> None:
        self._session = session

    async def __aenter__(self) -> Any:
        return self._session

    async def __aexit__(self, *_: object) -> None:
        return None


def _make_session(row: tuple[bool, bool] | None) -> Any:
    """Return a stub ``AsyncSession`` whose ``execute`` yields ``row``."""
    session = MagicMock()
    result = MagicMock()
    result.first = MagicMock(return_value=row)
    session.execute = AsyncMock(return_value=result)
    session.commit = AsyncMock()
    return session


# ---------------------------------------------------------------------------
# _user_is_admin contract
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_is_admin_true_when_is_admin_flag_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Row with ``(is_admin=True, is_ultra_admin=False)`` → True."""
    session = _make_session(row=(True, False))
    monkeypatch.setattr(
        score_module,
        "get_session",
        lambda: _SessionCtx(session),
    )
    assert await score_module._user_is_admin("admin@example.com") is True


@pytest.mark.asyncio
async def test_user_is_admin_true_when_is_ultra_admin_flag_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Row with ``(is_admin=False, is_ultra_admin=True)`` → True."""
    session = _make_session(row=(False, True))
    monkeypatch.setattr(
        score_module,
        "get_session",
        lambda: _SessionCtx(session),
    )
    assert await score_module._user_is_admin("admin@example.com") is True


@pytest.mark.asyncio
async def test_user_is_admin_false_for_tenant_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plain Free user row → False (the happy path for tenants)."""
    session = _make_session(row=(False, False))
    monkeypatch.setattr(
        score_module,
        "get_session",
        lambda: _SessionCtx(session),
    )
    assert await score_module._user_is_admin("alice@example.com") is False


@pytest.mark.asyncio
async def test_user_is_admin_false_when_row_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown user_id → False (no row fetched, default to non-admin)."""
    session = _make_session(row=None)
    monkeypatch.setattr(
        score_module,
        "get_session",
        lambda: _SessionCtx(session),
    )
    assert await score_module._user_is_admin("ghost@example.com") is False


@pytest.mark.asyncio
async def test_user_is_admin_false_on_db_blip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DB raises → fail-open False so a real user is never locked out."""

    def _broken_session() -> Any:
        raise RuntimeError("db blip")

    monkeypatch.setattr(score_module, "get_session", _broken_session)
    assert await score_module._user_is_admin("alice@example.com") is False


@pytest.mark.asyncio
async def test_user_is_admin_uuid_path_uses_uid_bind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """UUID-shaped input takes the ``CAST(:uid AS uuid)`` lookup branch."""
    session = _make_session(row=(True, False))
    monkeypatch.setattr(
        score_module,
        "get_session",
        lambda: _SessionCtx(session),
    )
    uid = "12345678-1234-1234-1234-123456789abc"
    assert await score_module._user_is_admin(uid) is True
    sql = str(session.execute.await_args.args[0])
    assert "CAST(:uid AS uuid)" in sql


# ---------------------------------------------------------------------------
# score_jobs short-circuits on the admin path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_score_jobs_skips_admin_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``score_jobs(user_id=admin)`` returns empty totals before any work.

    The ``OpenRouterBackend`` ctor is monkey-patched to raise — if the
    flow ever reaches it we know the admin-skip predicate didn't fire.
    """
    monkeypatch.setattr(
        score_module,
        "_user_is_admin",
        AsyncMock(return_value=True),
    )

    def _explode(*_args: Any, **_kw: Any) -> None:
        raise AssertionError(
            "OpenRouterBackend should never be constructed on the admin-skip path",
        )

    monkeypatch.setattr(score_module, "OpenRouterBackend", _explode)

    totals = await score_module.score_jobs(user_id="admin@example.com")
    assert totals == {"scored": 0, "failed": 0}


@pytest.mark.asyncio
async def test_score_jobs_proceeds_for_non_admin_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-admin id reaches the backend ctor (which we abort).

    Mirror of ``test_flows_score_attribution`` — the ctor is the first
    callable past the admin gate, so reaching it is sufficient evidence
    the gate let the request through.
    """
    monkeypatch.setattr(
        score_module,
        "_user_is_admin",
        AsyncMock(return_value=False),
    )
    monkeypatch.setattr(
        score_module,
        "get_settings_for_user",
        lambda _u: MagicMock(
            scoring=MagicMock(batch_size=10, concurrent_requests=1),
        ),
    )
    captured: dict[str, Any] = {}

    class _AbortAfterCtor(RuntimeError):
        pass

    def _capture_ctor(_settings: Any, **kwargs: Any) -> None:
        captured["user_id"] = kwargs.get("user_id")
        raise _AbortAfterCtor("captured")

    monkeypatch.setattr(score_module, "OpenRouterBackend", _capture_ctor)

    with pytest.raises(_AbortAfterCtor):
        await score_module.score_jobs(user_id="alice@example.com")

    assert captured["user_id"] == "alice@example.com"
