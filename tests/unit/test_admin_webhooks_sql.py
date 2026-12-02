"""MT-525 regression — admin webhook SQL must reference real columns.

The admin webhook routes (``/admin/webhooks*``) historically SELECTed
``event_type`` / ``last_error`` from ``webhook_inbox`` — neither column
exists. Real schema (per
``core/db/migrations/versions/2026_04_25_0008_billing_substrate.py``)
uses ``kind`` and ``error``. Every call 500'd on
``psycopg.errors.UndefinedColumn``.

These tests capture the exact SQL each route emits and assert that
the bad column names are absent and the real ones are present, so a
future schema rename can't regress the route to 500 silently.
"""

from __future__ import annotations

from typing import Any

import pytest

from api.routes.admin import webhooks as admin_webhooks


class _SQLCapture:
    """Capture every ``execute(stmt, …)`` SQL string for inspection."""

    class _R:
        def scalar_one_or_none(self) -> Any:
            return None

        def mappings(self) -> Any:
            class _M:
                def all(self) -> list[Any]:
                    return []

            return _M()

    def __init__(self) -> None:
        self.sqls: list[str] = []

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
        # ``stmt`` is a ``TextClause``; rendering via ``str`` yields the
        # raw SQL (``BindParameter``s appear as ``:name`` placeholders).
        self.sqls.append(str(stmt))
        return self._R()

    async def commit(self) -> None:  # for retry path's ``write_audit``
        return None


def _last_sql_lc(cap: _SQLCapture) -> str:
    """Return the most recent rendered SQL, lower-cased for substring matches."""
    assert cap.sqls, "session.execute was never called"
    return cap.sqls[-1].lower()


@pytest.mark.asyncio
async def test_webhooks_list_sql_uses_real_columns() -> None:
    """``GET /admin/webhooks`` must SELECT ``kind`` + ``error``, not the old names."""
    cap = _SQLCapture()
    await admin_webhooks.webhooks_list(cap)  # type: ignore[arg-type]
    sql = _last_sql_lc(cap)
    assert "event_type" not in sql
    assert "last_error" not in sql
    assert "kind" in sql
    # ``error`` is a column reference; bind via word-boundary check.
    import re

    assert re.search(r"\berror\b", sql)


@pytest.mark.asyncio
@pytest.mark.parametrize("status_filter", ["processed", "unprocessed", "error"])
async def test_webhooks_list_filter_sql_uses_real_columns(status_filter: str) -> None:
    """Each ``status`` filter branch must filter on the real columns."""
    cap = _SQLCapture()
    await admin_webhooks.webhooks_list(cap, status_filter=status_filter)  # type: ignore[arg-type]
    sql = _last_sql_lc(cap)
    assert "last_error" not in sql, "filter still references retired column"
    if status_filter == "unprocessed":
        assert "error is null" in sql
    if status_filter == "error":
        assert "error is not null" in sql


@pytest.mark.asyncio
async def test_webhooks_drift_sql_uses_real_subscription_snapshot_columns() -> None:
    """Drift route must not reference fictional cost_cents / drift_flag / plan_slug."""
    cap = _SQLCapture()
    await admin_webhooks.webhooks_drift(cap)  # type: ignore[arg-type]
    sql = _last_sql_lc(cap)
    for fictional in ("cost_cents", "drift_flag", "plan_slug"):
        assert fictional not in sql, f"SELECT references fictional col {fictional!r}"
    # Real schema columns we care about for the listing.
    for real in ("plan", "status", "captured_at", "external_subscription_id"):
        assert real in sql, f"missing real col {real!r}"


@pytest.mark.asyncio
async def test_webhooks_retry_sql_uses_real_error_column() -> None:
    """Retry UPDATE must clear ``error``, not ``last_error``."""
    from types import SimpleNamespace

    cap = _SQLCapture()
    actor = SimpleNamespace(id="00000000-0000-0000-0000-000000000001")
    # ``write_audit`` is invoked after the UPDATE; the capture session
    # accepts anything so the route reaches the 404 raise on the empty
    # ``scalar_one_or_none`` — that's fine for a SQL-shape test.
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        await admin_webhooks.webhooks_retry(
            event_id="deadbeef",
            session=cap,  # type: ignore[arg-type]
            actor=actor,  # type: ignore[arg-type]
        )
    # The first SQL is the UPDATE; later calls (audit) may follow but
    # the UPDATE shape is what MT-525 protects.
    update_sql = cap.sqls[0].lower()
    assert "last_error" not in update_sql
    assert "set processed_at = null, error = null" in update_sql
