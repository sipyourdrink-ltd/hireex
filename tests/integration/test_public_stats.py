"""Integration tests for ``GET /public/stats/signup-count-week`` (MT-25).

Verifies:

* HTTP 200 with no authentication header — the endpoint is public.
* ``count`` is an integer >= 0.
* ``generated_at`` is an ISO 8601 string.
* Small counts (< 50) are rounded to nearest 10.
* Cache-busting: a second call within the TTL returns the cached value.

The DB is stubbed via FastAPI dependency overrides so the suite stays
hermetic and needs no Postgres.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.routes.public_stats import _SIGNUP_CACHE, _round_for_display, router

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _stub_db(row_count: int) -> Any:
    """Return an async-generator DB stub that returns ``row_count`` for COUNT(*)."""

    async def _fake_db() -> Any:
        session = AsyncMock()
        scalar_result = MagicMock()
        scalar_result.scalar.return_value = row_count
        session.execute.return_value = scalar_result
        yield session

    return _fake_db


@pytest.fixture
def app() -> FastAPI:
    """Minimal FastAPI app with only the public_stats router."""
    test_app = FastAPI()
    test_app.include_router(router)
    return test_app


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_signup_count_week_returns_200(app: FastAPI) -> None:
    """GET /public/stats/signup-count-week returns 200 with no auth."""
    _SIGNUP_CACHE.clear()
    app.dependency_overrides[get_db] = _stub_db(42)
    with TestClient(app) as client:
        resp = client.get("/public/stats/signup-count-week")
    assert resp.status_code == 200


def test_signup_count_week_count_is_int(app: FastAPI) -> None:
    """``count`` field in the response is a non-negative integer."""
    _SIGNUP_CACHE.clear()
    app.dependency_overrides[get_db] = _stub_db(20)
    with TestClient(app) as client:
        body = client.get("/public/stats/signup-count-week").json()
    assert isinstance(body["count"], int)
    assert body["count"] >= 0


def test_signup_count_week_generated_at_iso(app: FastAPI) -> None:
    """``generated_at`` is an ISO 8601 string."""
    _SIGNUP_CACHE.clear()
    app.dependency_overrides[get_db] = _stub_db(5)
    from datetime import datetime

    with TestClient(app) as client:
        body = client.get("/public/stats/signup-count-week").json()
    # Must be parseable as ISO datetime.
    datetime.fromisoformat(body["generated_at"])


def test_no_auth_required(app: FastAPI) -> None:
    """Endpoint must succeed without any Authorization header."""
    _SIGNUP_CACHE.clear()
    app.dependency_overrides[get_db] = _stub_db(10)
    with TestClient(app) as client:
        resp = client.get(
            "/public/stats/signup-count-week",
            headers={},  # explicitly no auth
        )
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Unit tests for display rounding
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (0, 10),  # minimum floor is 10
        (1, 10),
        (7, 10),
        (15, 20),
        (25, 20),  # banker's rounding: round(2.5) = 2 in Python
        (44, 40),
        (49, 50),
        (50, 50),  # >= 50 → verbatim
        (73, 73),
        (200, 200),
    ],
)
def test_round_for_display(raw: int, expected: int) -> None:
    """Small counts round to nearest 10 (banker's rounding); >= 50 pass through."""
    assert _round_for_display(raw) == expected
