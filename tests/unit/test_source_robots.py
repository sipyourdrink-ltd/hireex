"""robots.txt per source host (review round 2, compliance C-1).

Mocked robots.txt answers: allow, disallow, refusals and fetch errors. A
disallow, an unreadable robots.txt or a refused one makes the source
unavailable for the run (like a 403/429), with no board request made.
Results are cached per origin; the fetch carries the honest User-Agent.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

from core.sources import robots
from core.sources.ats_direct import adapter as ats
from core.sources.base import SourceUnavailable
from core.sources.remote_rss import adapter as remote_adapter

pytestmark = pytest.mark.usefixtures("real_robots")

_REMOTE = remote_adapter._REMOTEOK_URL
_REMOTE_ROBOTS = "https://remoteok.com/robots.txt"


async def _remoteok_rows() -> list[dict[str, Any]]:
    adapter = remote_adapter.RemoteOKAdapter()
    await adapter.initialize()
    try:
        return await adapter.search_jobs("python", limit=5)
    finally:
        await adapter.teardown()


def _board(router: respx.MockRouter) -> respx.Route:
    return router.get(_REMOTE).mock(
        return_value=httpx.Response(200, json=[{"legal": "x"}])
    )


@pytest.mark.asyncio
async def test_allowed_path_is_fetched_with_the_honest_agent() -> None:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        rules = router.get(_REMOTE_ROBOTS).mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
        )
        board = _board(router)
        assert await _remoteok_rows() == []
        assert board.call_count == 1
        assert rules.calls[0].request.headers["user-agent"].startswith("HireEx/")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        "User-agent: *\nDisallow: /\n",
        "User-agent: HireEx\nDisallow: /remote-jobs\n",
    ],
)
async def test_disallow_makes_the_source_unavailable(body: str) -> None:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        router.get(_REMOTE_ROBOTS).mock(return_value=httpx.Response(200, text=body))
        board = _board(router)
        with pytest.raises(SourceUnavailable, match=r"robots\.txt disallows"):
            await _remoteok_rows()
        assert board.call_count == 0


@pytest.mark.asyncio
async def test_rules_for_other_agents_do_not_apply() -> None:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        router.get(_REMOTE_ROBOTS).mock(
            return_value=httpx.Response(200, text="User-agent: OtherBot\nDisallow: /\n")
        )
        board = _board(router)
        await _remoteok_rows()
        assert board.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 410])
async def test_missing_robots_means_no_rules(status: int) -> None:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        router.get(_REMOTE_ROBOTS).mock(return_value=httpx.Response(status))
        board = _board(router)
        await _remoteok_rows()
        assert board.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(403),
        httpx.Response(429),
        httpx.Response(503),
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
    ],
)
async def test_unreadable_or_refused_robots_is_conservative(answer: Any) -> None:
    """A robots.txt we cannot read means the source is unavailable for now."""
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        route = router.get(_REMOTE_ROBOTS)
        if isinstance(answer, Exception):
            route.mock(side_effect=answer)
        else:
            route.mock(return_value=answer)
        board = _board(router)
        with pytest.raises(SourceUnavailable, match=r"robots\.txt"):
            await _remoteok_rows()
        assert board.call_count == 0


@pytest.mark.asyncio
async def test_robots_is_cached_per_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        rules = router.get(_REMOTE_ROBOTS).mock(
            return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
        )
        _board(router)
        await _remoteok_rows()
        await _remoteok_rows()
        assert rules.call_count == 1
        # After the TTL the file is read again.
        clock = robots.time.monotonic() + robots.TTL_OK_S + 1
        monkeypatch.setattr(robots.time, "monotonic", lambda: clock)
        await _remoteok_rows()
        assert rules.call_count == 2


@pytest.mark.asyncio
async def test_failed_fetch_is_retried_after_the_short_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        rules = router.get(_REMOTE_ROBOTS).mock(return_value=httpx.Response(503))
        _board(router)
        with pytest.raises(SourceUnavailable):
            await _remoteok_rows()
        rules.mock(return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n"))
        with pytest.raises(SourceUnavailable):  # still cached
            await _remoteok_rows()
        clock = robots.time.monotonic() + robots.TTL_ERROR_S + 1
        monkeypatch.setattr(robots.time, "monotonic", lambda: clock)
        await _remoteok_rows()
        assert rules.call_count == 2


@pytest.mark.asyncio
async def test_ats_loop_stops_at_a_disallowed_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _slugs(_key: str) -> list[str]:
        return ["acme", "beta"]

    async def _instant() -> None:
        return None

    monkeypatch.setattr(ats, "load_companies_with_seed", _slugs)
    monkeypatch.setattr(ats, "_polite_sleep", _instant)
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        router.get("https://boards-api.greenhouse.io/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /v1/\n")
        )
        boards = router.get(path__regex=r"^/v1/boards/").mock(
            return_value=httpx.Response(200, json={"jobs": []})
        )
        adapter = ats.GreenhouseAdapter()
        await adapter.initialize()
        try:
            with pytest.raises(SourceUnavailable, match=r"robots\.txt"):
                await adapter.search_jobs("python")
        finally:
            await adapter.teardown()
        assert boards.call_count == 0
