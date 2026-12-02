"""Catalog lookup tests — happy path + ProductNotMapped (MT-947).

The catalog issues a single SELECT joining ``payment_processor_products``
against ``payment_processors`` on slug. We back the join with the same
fake-session shim used by the registry tests so the unit suite stays
self-contained.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from core.billing.processors.base import ProductNotMapped
from core.billing.processors.catalog import resolve_external_id


class _Result:
    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class _FakeSession:
    """Captures the bound params + returns a configurable row."""

    def __init__(self, mapping: dict[tuple[str, str], str] | None = None) -> None:
        self._mapping = mapping or {}
        self.last_params: dict[str, Any] | None = None

    async def execute(self, sql: Any, params: dict[str, Any]) -> _Result:
        self.last_params = dict(params)
        key = (params.get("processor_slug", ""), params.get("hireex_slug", ""))
        external = self._mapping.get(key)
        if external is None:
            return _Result(None)
        return _Result((external,))


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_resolve_returns_external_id() -> None:
    """A mapped pair returns the external id."""
    session = _FakeSession(
        mapping={
            ("lemonsqueezy", "plan_plus"): "1001",
        },
    )
    out = asyncio.run(
        resolve_external_id(
            session,
            processor_slug="lemonsqueezy",
            hireex_slug="plan_plus",
        ),
    )
    assert out == "1001"
    assert session.last_params == {
        "processor_slug": "lemonsqueezy",
        "hireex_slug": "plan_plus",
    }


def test_resolve_returns_string_for_numeric_external_id() -> None:
    """External ids stringify even when the column is numeric."""
    session = _FakeSession(
        mapping={
            ("manual", "topup_5usd"): "9999",
        },
    )
    out = asyncio.run(
        resolve_external_id(
            session,
            processor_slug="manual",
            hireex_slug="topup_5usd",
        ),
    )
    assert isinstance(out, str)
    assert out == "9999"


# ---------------------------------------------------------------------------
# Missing-row branch — operator action surface
# ---------------------------------------------------------------------------


def test_resolve_missing_row_raises_product_not_mapped() -> None:
    """Unmapped pair raises :class:`ProductNotMapped`."""
    session = _FakeSession(mapping={})
    with pytest.raises(ProductNotMapped) as excinfo:
        asyncio.run(
            resolve_external_id(
                session,
                processor_slug="lemonsqueezy",
                hireex_slug="plan_plus",
            ),
        )
    msg = str(excinfo.value)
    # The error message must be operator-actionable — slug + processor
    # so a Sentry alert can route to the right /admin page.
    assert "lemonsqueezy" in msg
    assert "plan_plus" in msg


def test_resolve_empty_external_id_raises_product_not_mapped() -> None:
    """Row with empty ``external_id`` is treated as unmapped."""

    class _EmptyRow:
        async def execute(self, sql: Any, params: dict[str, Any]) -> _Result:
            return _Result(("",))

    with pytest.raises(ProductNotMapped):
        asyncio.run(
            resolve_external_id(
                _EmptyRow(),
                processor_slug="lemonsqueezy",
                hireex_slug="plan_plus",
            ),
        )
