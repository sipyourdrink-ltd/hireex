"""Sources whose robots rules refuse us are offered as unavailable, with why."""

from __future__ import annotations

import httpx
import pytest

from domain.sources import FetchRequest, SourceFailure, build_registry, get_adapter


@pytest.mark.parametrize(
    ("name", "request_"),
    [
        ("ashby", FetchRequest("ashby", slug="acme")),
        ("smartrecruiters", FetchRequest("smartrecruiters", slug="acme")),
        ("airtable", FetchRequest("airtable", feed="https://airtable.com/shrAbc/appAbc")),
    ],
)
async def test_an_unavailable_source_says_why_and_sends_nothing(
    name: str, request_: FetchRequest
) -> None:
    entry = get_adapter(name)
    assert entry is not None and not entry.available
    assert "robots.txt" in (entry.unavailable_reason or "")
    seen: list[httpx.Request] = []

    def reply(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    async with build_registry(
        "ops@example.org", transport=httpx.MockTransport(reply)
    ) as registry:
        with pytest.raises(SourceFailure, match="robots.txt"):
            async for _ in registry.stream(request_):
                pass
    assert seen == []
