"""MT-542 regression: LinkedIn ``_fetch_with_retry`` must honour the
``Retry-After`` header on 429 responses. The legacy code capped backoff
at 5 s and ignored the header, which let LinkedIn escalate the IP into
a challenge loop.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from core.sources.linkedin.api import LinkedInAdapter


def _make_response(
    status: int,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    req = httpx.Request("GET", "https://www.linkedin.com/jobs/test")
    return httpx.Response(status, request=req, headers=headers or {})


@pytest.mark.asyncio
async def test_429_retry_after_seconds_is_honoured() -> None:
    """A 429 with ``Retry-After: 60`` must wait at least 60 s."""
    adapter = LinkedInAdapter(credentials={})
    await adapter.initialize()

    # First two calls 429, third one 200. Header tells us 60 s budget.
    responses = [
        _make_response(429, {"Retry-After": "60"}),
        _make_response(429, {"Retry-After": "60"}),
        _make_response(200),
    ]
    adapter._http.get = AsyncMock(side_effect=responses)
    sleeps: list[float] = []

    async def _capture_sleep(delay: float) -> None:
        sleeps.append(delay)

    with patch(
        "core.sources.linkedin.api.asyncio.sleep",
        new=AsyncMock(side_effect=_capture_sleep),
    ):
        result = await adapter._fetch_with_retry(
            "https://www.linkedin.com/jobs/test",
            op="probe",
            attempts=3,
        )

    await adapter.aclose()
    assert result is not None
    assert result.status_code == 200
    # Filter out the sub-second rate-limit pacing sleeps; only the
    # backoff sleeps (one per retry) should be visible at >= 60 s.
    backoff_sleeps = [s for s in sleeps if s >= 1.0]
    assert backoff_sleeps
    assert all(s >= 60.0 for s in backoff_sleeps)


@pytest.mark.asyncio
async def test_429_no_retry_after_falls_back_to_exp_backoff() -> None:
    """Missing header keeps the legacy exp-backoff floor (~0.8-5.9 s)."""
    adapter = LinkedInAdapter(credentials={})
    await adapter.initialize()
    responses = [
        _make_response(429),  # no Retry-After
        _make_response(200),
    ]
    adapter._http.get = AsyncMock(side_effect=responses)
    sleeps: list[float] = []

    async def _capture_sleep(delay: float) -> None:
        sleeps.append(delay)

    with patch(
        "core.sources.linkedin.api.asyncio.sleep",
        new=AsyncMock(side_effect=_capture_sleep),
    ):
        result = await adapter._fetch_with_retry(
            "https://www.linkedin.com/jobs/test",
            op="probe",
            attempts=2,
        )

    await adapter.aclose()
    assert result is not None
    assert result.status_code == 200
    # Single backoff sleep; bounded by exp-backoff cap (5.0 + 0.9 jitter).
    backoff = [s for s in sleeps if s >= 0.5]
    assert backoff
    assert backoff[0] <= 6.0


@pytest.mark.asyncio
async def test_retry_after_caps_at_max_to_prevent_wedge() -> None:
    """A pathological ``Retry-After: 1d`` is clamped by ``max_retry_after``."""
    adapter = LinkedInAdapter(credentials={})
    await adapter.initialize()
    responses = [
        _make_response(429, {"Retry-After": "86400"}),  # 1 day
        _make_response(200),
    ]
    adapter._http.get = AsyncMock(side_effect=responses)
    sleeps: list[float] = []

    async def _capture_sleep(delay: float) -> None:
        sleeps.append(delay)

    with patch(
        "core.sources.linkedin.api.asyncio.sleep",
        new=AsyncMock(side_effect=_capture_sleep),
    ):
        await adapter._fetch_with_retry(
            "https://www.linkedin.com/jobs/test",
            op="probe",
            attempts=2,
            max_retry_after=120.0,
        )

    await adapter.aclose()
    backoff = [s for s in sleeps if s >= 1.0]
    assert backoff
    assert max(backoff) <= 120.0


def test_parse_retry_after_supports_seconds_and_dates() -> None:
    parse = LinkedInAdapter._parse_retry_after
    assert parse("30") == 30.0
    assert parse("0") is None
    assert parse(None) is None
    assert parse("not-a-number") is None
    # Far-future HTTP-date returns positive delta.
    delta = parse("Fri, 31 Dec 2099 23:59:59 GMT")
    assert delta is not None
    assert delta > 0
