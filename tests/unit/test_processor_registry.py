"""Registry-level tests — active-row invariant + cache TTL.

The registry is exercised through a tiny in-memory ``AsyncSession``
double instead of the real DB so unit tests stay fast and don't need
the new migration applied locally. The double only implements
``execute(text(...))`` returning a row tuple — that's all
:func:`get_active` and :func:`get_by_slug` ever consult.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from core.billing.processors import registry
from core.billing.processors.adapters.manual import ManualAdapter
from core.billing.processors.registry import (
    PaymentProcessorNotFound,
    clear_cache,
    get,
    get_active,
    get_by_slug,
)


# No adapter is built while HIREEX_BILLING__PROVIDER=none (the default).
pytestmark = pytest.mark.usefixtures("billing_manual")

# ---------------------------------------------------------------------------
# In-memory fake AsyncSession: the registry only needs ``execute`` returning
# a result with ``fetchone()`` yielding ``(slug, config_jsonb_dict_or_str)``.
# ---------------------------------------------------------------------------


class _Result:
    """Bare-bones DB result holding a single row."""

    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class _FakeSession:
    """Tiny ``AsyncSession`` shim — answers one question per row."""

    def __init__(self, rows: dict[str, dict[str, Any] | str | None]) -> None:
        # Keys: a substring of the SQL clause that disambiguates the
        # call site ('is_active' for get_active, 'slug = :slug' for
        # get_by_slug). Values: the (slug, config) tuple to return,
        # or None for "no match".
        self._rows = rows

    async def execute(self, sql: Any, params: dict[str, Any]) -> _Result:
        sql_str = str(sql)
        if "is_active IS TRUE" in sql_str:
            row = self._rows.get("active")
        elif "slug = :slug" in sql_str:
            row = self._rows.get(params.get("slug", ""))
        else:
            row = None
        if row is None:
            return _Result(None)
        if isinstance(row, dict):
            slug = str(row.get("slug"))
            config = row.get("config_jsonb")
            return _Result((slug, config))
        return _Result(None)


@pytest.fixture(autouse=True)
def _bust_cache() -> None:
    """Drop the per-process adapter cache between tests."""
    clear_cache()
    yield
    clear_cache()


# ---------------------------------------------------------------------------
# get_active happy path + missing-row 503
# ---------------------------------------------------------------------------


def test_get_active_returns_registered_adapter() -> None:
    """A row with slug ``manual`` returns a :class:`ManualAdapter`."""
    session = _FakeSession(
        rows={
            "active": {
                "slug": "manual",
                "config_jsonb": {"foo": "bar"},
            },
        },
    )
    adapter = asyncio.run(get_active(session))
    assert isinstance(adapter, ManualAdapter)
    assert adapter.slug == "manual"


def test_get_active_no_active_row_raises() -> None:
    """Zero ``is_active`` rows raises :class:`PaymentProcessorNotFound`."""
    session = _FakeSession(rows={"active": None})
    with pytest.raises(PaymentProcessorNotFound):
        asyncio.run(get_active(session))


def test_get_active_unknown_slug_raises() -> None:
    """An ``is_active`` row whose slug has no adapter raises."""
    session = _FakeSession(
        rows={"active": {"slug": "made-up-provider", "config_jsonb": {}}},
    )
    with pytest.raises(PaymentProcessorNotFound):
        asyncio.run(get_active(session))


# ---------------------------------------------------------------------------
# get_by_slug
# ---------------------------------------------------------------------------


def test_get_by_slug_finds_inactive_row() -> None:
    """``get_by_slug`` returns an adapter regardless of ``is_active``."""
    session = _FakeSession(
        rows={
            "manual": {"slug": "manual", "config_jsonb": {}},
        },
    )
    adapter = asyncio.run(get_by_slug(session, "manual"))
    assert adapter.slug == "manual"


def test_get_by_slug_missing_row_raises() -> None:
    """Missing slug surfaces :class:`PaymentProcessorNotFound`."""
    session = _FakeSession(rows={})
    with pytest.raises(PaymentProcessorNotFound):
        asyncio.run(get_by_slug(session, "manual"))


# ---------------------------------------------------------------------------
# get(slug) sync convenience
# ---------------------------------------------------------------------------


def test_get_sync_unknown_slug_raises() -> None:
    """``get('does-not-exist')`` raises :class:`PaymentProcessorNotFound`."""
    with pytest.raises(PaymentProcessorNotFound):
        get("does-not-exist")


def test_get_sync_known_slug_returns_instance() -> None:
    """``get('manual')`` returns a :class:`ManualAdapter`."""
    adapter = get("manual", config={})
    assert isinstance(adapter, ManualAdapter)


# ---------------------------------------------------------------------------
# Cache: same (slug, config_hash) returns the same instance within TTL,
# and a config edit busts the cache.
# ---------------------------------------------------------------------------


def test_cache_returns_same_instance_within_ttl() -> None:
    """Two calls with identical config return the same instance."""
    a1 = get("manual", config={"k": 1})
    a2 = get("manual", config={"k": 1})
    assert a1 is a2


def test_cache_config_change_returns_new_instance() -> None:
    """Different config bytes → different cache key → new instance."""
    a1 = get("manual", config={"k": 1})
    a2 = get("manual", config={"k": 2})
    assert a1 is not a2


def test_cache_ttl_expiry_bust(monkeypatch: pytest.MonkeyPatch) -> None:
    """Past the 30 s TTL the cached instance is rebuilt."""
    fake_clock = {"now": 0.0}

    def _now() -> float:
        return fake_clock["now"]

    monkeypatch.setattr(registry, "_now", _now)

    fake_clock["now"] = 100.0
    a1 = get("manual", config={"k": "x"})

    fake_clock["now"] = 100.0 + 1.0  # well within TTL
    a2 = get("manual", config={"k": "x"})
    assert a1 is a2

    fake_clock["now"] = 100.0 + 31.0  # past 30 s TTL
    a3 = get("manual", config={"k": "x"})
    assert a3 is not a1


def test_get_active_handles_jsonb_string_payload() -> None:
    """Some drivers hand JSONB back as a string — registry coerces it."""
    session = _FakeSession(
        rows={
            "active": {
                "slug": "manual",
                "config_jsonb": json.dumps({"k": "v"}),
            },
        },
    )
    adapter = asyncio.run(get_active(session))
    assert isinstance(adapter, ManualAdapter)
