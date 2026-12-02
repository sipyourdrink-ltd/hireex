"""Compliance C-1: a 403 or 429 marks the source unavailable for the run.

No second request is made — not to another address, not with another
User-Agent, not with a key — and the ingest retry layer does not retry.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

from core.sources.ats_direct import adapter as ats
from core.sources.base import SourceUnavailable
from core.sources.remote_rss import adapter as remote_adapter
from core.sources.remote_rss.adapter import RemoteOKAdapter
from flows import ingest as ingest_flow

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _instant() -> None:
        return None

    monkeypatch.setattr(ats, "_polite_sleep", _instant)


@pytest.mark.parametrize("status", [403, 429])
async def test_remoteok_refusal_is_unavailable_without_retry(status: int) -> None:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        route = router.get(remote_adapter._REMOTEOK_URL).mock(
            return_value=httpx.Response(status)
        )
        adapter = RemoteOKAdapter()
        await adapter.initialize()
        with pytest.raises(SourceUnavailable) as excinfo:
            # Through the ingest retry layer: it must not retry a refusal.
            await ingest_flow.fetch_jobs_from_source(
                "remoteok", "python", adapter=adapter, limit=5
            )
        await adapter.teardown()
        assert route.call_count == 1
        assert len(router.calls) == 1
    assert excinfo.value.status == status


@pytest.mark.parametrize("status", [403, 429])
async def test_ats_refusal_stops_the_source(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _slugs(_key: str) -> list[str]:
        return ["acme", "globex"]

    monkeypatch.setattr(ats, "load_companies_with_seed", _slugs)
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        router.get(path__regex=r"^/v1/boards/[^/]+/jobs$").mock(
            return_value=httpx.Response(status)
        )
        adapter = ats.GreenhouseAdapter()
        await adapter.initialize()
        with pytest.raises(SourceUnavailable):
            await adapter.search_jobs("python", limit=5)
        await adapter.teardown()
        # One request for the first slug; the second slug is never fetched.
        assert len(router.calls) == 1
        assert "/boards/acme/" in str(router.calls[0].request.url)


async def test_ingest_reports_the_source_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    async def _refused(**kwargs: Any) -> list[dict]:
        calls.append(kwargs)
        raise SourceUnavailable("remoteok", 429)

    class _Ckpt:
        def __init__(self, **_: Any) -> None:
            pass

        def load(self) -> _Ckpt:
            return self

        def is_done(self, *_: Any) -> bool:
            return False

    monkeypatch.setattr(ingest_flow, "fetch_jobs_from_source", _refused)
    monkeypatch.setattr(ingest_flow, "IngestCheckpoint", _Ckpt)
    monkeypatch.setattr(
        ingest_flow, "get_enabled_names", lambda user_id=None: ["remoteok"]
    )
    stats = await ingest_flow.ingest_jobs(
        "python", None, "remoteok", 5, user_id="owner@localhost"
    )
    assert stats["source_unavailable"] == 1
    assert stats["unavailable_status"] == 429
    assert len(calls) == 1
