"""Unit tests for ``core.admin.mode`` (MT-19).

Covers the resolver order: env → DB → default. Env always wins.
"""

from __future__ import annotations

from typing import Never

import pytest

from core.admin.mode import get_mode
from core.config import Settings


@pytest.mark.asyncio
async def test_env_pinned_mode_wins_over_db(monkeypatch: pytest.MonkeyPatch) -> None:
    """``HIREEX_ADMIN__MODE=live`` short-circuits the DB lookup."""
    monkeypatch.setenv("HIREEX_ADMIN__MODE", "live")
    s = Settings()

    # Session is never touched — pass a stub that would fail on use.
    class _ExplodingSession:
        async def execute(self, *_a, **_kw) -> Never:
            raise AssertionError("session.execute should not be called")

    mode = await get_mode(_ExplodingSession(), s)  # type: ignore[arg-type]
    assert mode == "live"


@pytest.mark.asyncio
async def test_invalid_env_value_in_resolver_falls_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Garbage piped to ``_resolve_env`` (raw read) returns ``None``."""
    monkeypatch.setenv("HIREEX_ADMIN__MODE", "wibble")
    # Read the env directly via the resolver: pydantic-settings would
    # raise on Settings() construction (Literal validation), so we
    # exercise the helper.
    from core.admin.mode import _resolve_env

    assert _resolve_env() is None


@pytest.mark.asyncio
async def test_db_value_wins_when_env_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No env → row value wins."""
    monkeypatch.delenv("HIREEX_ADMIN__MODE", raising=False)

    class _Row:
        def scalar_one_or_none(self) -> str:
            return '"live"'  # JSONB returned as a quoted JSON string

    class _StubSession:
        async def execute(self, *_a, **_kw):
            return _Row()

    s = Settings()
    mode = await get_mode(_StubSession(), s)  # type: ignore[arg-type]
    assert mode == "live"


@pytest.mark.asyncio
async def test_default_when_env_and_db_both_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No env, no DB row → AdminSettings default (``preflight``)."""
    monkeypatch.delenv("HIREEX_ADMIN__MODE", raising=False)

    class _Row:
        def scalar_one_or_none(self) -> None:
            return None

    class _StubSession:
        async def execute(self, *_a, **_kw):
            return _Row()

    s = Settings()
    assert s.admin.mode == "preflight"
    mode = await get_mode(_StubSession(), s)  # type: ignore[arg-type]
    assert mode == "preflight"
