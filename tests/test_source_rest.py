"""A refusal rests its source across runs, not only inside the run that saw it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.services.source_sync import PostgresSourceSync, resting_sources
from domain.sources import FetchRequest, SourceRefused, build_registry
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)


class Board:
    def __init__(self, status: int, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self.headers = headers or {}
        self.requests = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(self.status, headers=self.headers, json={"jobs": []})


async def _run(board: Board, now: datetime, slug: str = "acme") -> str | None:
    async with build_registry(
        "ops@example.org",
        transport=httpx.MockTransport(board),
        clock=lambda: now,
        min_interval=0.001,
        sync_policy=PostgresSourceSync(),
    ) as registry:
        try:
            async for _ in registry.stream(FetchRequest("greenhouse", slug=slug)):
                pass
        except SourceRefused as error:
            return error.reason
    return None


@pytest.mark.parametrize(
    ("status", "headers", "rest"),
    [
        (429, {"Retry-After": "7200"}, timedelta(hours=2)),
        (429, {}, timedelta(hours=1)),
        (403, {}, timedelta(hours=24)),
        (401, {"Retry-After": "99999999"}, timedelta(days=7)),
        (429, {"Retry-After": "Fri, 11 Dec 2026 15:00:00 GMT"}, timedelta(hours=3)),
    ],
)
async def test_the_next_run_waits_out_the_refusal(
    discovery_database: str, status: int, headers: dict[str, str], rest: timedelta
) -> None:
    board = Board(status, headers)
    assert str(status) in (await _run(board, NOW) or "")
    assert await resting_sources(["greenhouse", "lever"], NOW) == {"greenhouse": NOW + rest}

    seen = board.requests
    reason = await _run(board, NOW + rest - timedelta(seconds=1), slug="another")
    assert reason == f"resting until {(NOW + rest).isoformat()} after a refusal"
    assert board.requests == seen

    board.status = 200
    assert await _run(board, NOW + rest) is None
    assert board.requests > seen
    assert await resting_sources(["greenhouse"], NOW + rest) == {}


async def test_a_server_error_rests_nothing(discovery_database: str) -> None:
    board = Board(500)
    with pytest.raises(Exception, match="500"):
        await _run(board, NOW)
    assert await resting_sources(["greenhouse"], NOW) == {}
