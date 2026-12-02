"""MT-252 — ``fetch_scored_axes`` reads from ``job_scores`` (not ``job_listings``).

Pre-MT-252 the helper read from ``job_listings``, where score columns
were dropped by MT-04 — every fresh row's axes were NULL and the cosine-
dedup score-reuse path silently degraded into a no-op. This test
captures the new contract: the function joins ``job_scores`` keyed on
``(job_id, user_id)``, and short-circuits to ``{}`` when ``user_id`` is
absent (no cross-tenant leak).
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import patch

from core.semantic import store as store_module


def _run(coro: Any) -> Any:
    return asyncio.get_event_loop().run_until_complete(coro)


class _FakeRow:
    """Pretend SQLAlchemy row with attribute access on score columns."""

    def __init__(self, **values: Any) -> None:
        for k, v in values.items():
            setattr(self, k, v)


class _FakeResult:
    def __init__(self, row: _FakeRow | None) -> None:
        self._row = row

    def first(self) -> _FakeRow | None:
        return self._row


class _FakeSession:
    """Captures the executed SQL + bound params for assertion."""

    def __init__(self, row: _FakeRow | None) -> None:
        self.row = row
        self.last_sql: str | None = None
        self.last_params: dict[str, Any] | None = None

    async def execute(self, stmt: Any, params: dict[str, Any]) -> _FakeResult:
        self.last_sql = str(stmt)
        self.last_params = params
        return _FakeResult(self.row)


@asynccontextmanager
async def _fake_session_ctx(session: _FakeSession) -> Any:
    yield session


def test_fetch_returns_empty_dict_when_user_id_missing() -> None:
    """No ``user_id`` ⇒ short-circuit to ``{}`` (no cross-tenant leak)."""
    result = _run(store_module.fetch_scored_axes(123))
    assert result == {}


def test_fetch_reads_from_job_scores_with_user_id() -> None:
    """The SELECT must target ``job_scores`` and bind ``user_id``."""
    expected_axes = dict.fromkeys(store_module._SCORED_AXES_COLUMNS, 0.5)
    expected_axes["unified_score"] = 75.0
    fake_row = _FakeRow(**expected_axes)
    session = _FakeSession(fake_row)

    with patch.object(
        store_module,
        "get_session",
        lambda: _fake_session_ctx(session),
    ):
        result = _run(
            store_module.fetch_scored_axes(123, user_id="alice@example.com"),
        )

    assert result["unified_score"] == 75.0
    assert "FROM job_scores" in (session.last_sql or "")
    assert "FROM job_listings" not in (session.last_sql or "")
    assert (session.last_params or {}).get("user_id") == "alice@example.com"
    assert (session.last_params or {}).get("job_id") == 123


def test_fetch_returns_empty_when_no_score_row() -> None:
    """Donor scored for a different user ⇒ return ``{}``, fall through."""
    session = _FakeSession(None)
    with patch.object(
        store_module,
        "get_session",
        lambda: _fake_session_ctx(session),
    ):
        result = _run(
            store_module.fetch_scored_axes(99, user_id="bob@example.com"),
        )
    assert result == {}
