"""Unit tests for :mod:`core.sources.linkedin.session_guard`."""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest
import respx

from core.sources.linkedin.session_guard import (
    WARM_UP_URL,
    SessionGuardError,
    in_quiet_hours,
    warm_up,
)

# ---------------------------------------------------------------------------
# in_quiet_hours
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now_str", "window", "expected"),
    [
        # Same-day window
        ("2026-04-21T12:00:00+00:00", "09:00-17:00", True),
        ("2026-04-21T17:00:00+00:00", "09:00-17:00", False),  # exclusive end
        ("2026-04-21T08:59:00+00:00", "09:00-17:00", False),
        # Midnight-spanning window
        ("2026-04-21T23:30:00+00:00", "22:00-07:00", True),
        ("2026-04-21T03:00:00+00:00", "22:00-07:00", True),
        ("2026-04-21T07:00:00+00:00", "22:00-07:00", False),
        ("2026-04-21T12:00:00+00:00", "22:00-07:00", False),
        # Boundary at start: start is inclusive.
        ("2026-04-21T22:00:00+00:00", "22:00-07:00", True),
    ],
)
def test_in_quiet_hours_variants(now_str: str, window: str, expected: bool) -> None:
    now = datetime.fromisoformat(now_str)
    assert in_quiet_hours(now, window) is expected


def test_empty_window_is_false() -> None:
    assert in_quiet_hours(datetime.now().astimezone(), "") is False
    assert in_quiet_hours(datetime.now().astimezone(), None) is False


def test_malformed_window_is_false() -> None:
    now = datetime.fromisoformat("2026-04-21T12:00:00+00:00")
    assert in_quiet_hours(now, "not-a-window") is False
    assert in_quiet_hours(now, "25:00-07:00") is False  # parse fails downstream


def test_none_now_uses_current_time() -> None:
    # "00:00-00:00" parses cleanly; start == end means empty window.
    assert in_quiet_hours(None, "00:00-00:00") is False


# ---------------------------------------------------------------------------
# warm_up
# ---------------------------------------------------------------------------


class _FakeSession:
    def __init__(self) -> None:
        self.headers = {"X-Test": "1"}
        self.cookies = {"li_at": "abc"}


@pytest.fixture
def no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    recorded: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded.append(delay)

    import core.sources.linkedin.session_guard as sg

    monkeypatch.setattr(sg.asyncio, "sleep", fake_sleep)
    return recorded


@pytest.mark.asyncio
async def test_warm_up_200_sleeps_jitter(no_real_sleep: list[float]) -> None:
    async with httpx.AsyncClient() as client:
        with respx.mock(base_url="https://www.linkedin.com") as router:
            router.get("/voyager/api/me").respond(200, json={"ok": True})
            await warm_up(_FakeSession(), client)
    assert len(no_real_sleep) == 1
    assert 2.0 <= no_real_sleep[0] <= 5.0


@pytest.mark.asyncio
async def test_warm_up_non_200_raises(no_real_sleep: list[float]) -> None:
    async with httpx.AsyncClient() as client:
        with respx.mock(base_url="https://www.linkedin.com") as router:
            router.get("/voyager/api/me").respond(401, json={"error": "no"})
            with pytest.raises(SessionGuardError):
                await warm_up(_FakeSession(), client)
    assert no_real_sleep == []


@pytest.mark.asyncio
async def test_warm_up_forwards_session_headers_and_cookies(
    no_real_sleep: list[float],
) -> None:
    session = _FakeSession()
    async with httpx.AsyncClient() as client:
        with respx.mock(base_url="https://www.linkedin.com") as router:
            route = router.get("/voyager/api/me").respond(200, json={})
            await warm_up(session, client)
    request = route.calls.last.request
    assert request.headers["x-test"] == "1"
    assert "li_at=abc" in request.headers.get("cookie", "")


@pytest.mark.asyncio
async def test_warm_up_works_without_session_attrs(
    no_real_sleep: list[float],
) -> None:
    async with httpx.AsyncClient() as client:
        with respx.mock(base_url="https://www.linkedin.com") as router:
            router.get("/voyager/api/me").respond(200, json={})
            await warm_up(object(), client)
    assert len(no_real_sleep) == 1


def test_warm_up_url_constant() -> None:
    assert WARM_UP_URL == "https://www.linkedin.com/voyager/api/me"
