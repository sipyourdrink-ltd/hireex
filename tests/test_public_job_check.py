"""Synthetic contract tests; no DB, provider, credentials or real network."""
import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from domain.public_job_check import PublicJobClient

FIXTURE = Path(__file__).parents[1] / "docs/examples/catalog-check.json"
KEY = json.loads(FIXTURE.read_text())["fingerprint"]


def test_contract():
    async def scenario():
        now = datetime(2026, 12, 10, 12, tzinfo=UTC)
        calls = []
        answer = json.loads(FIXTURE.read_text())
        failure = False

        def handler(req):
            calls.append(req)
            assert str(req.url) == "http://127.0.0.1:8765/v1/check_job"
            assert json.loads(req.content) == {"lookup": KEY}
            assert "authorization" not in req.headers
            if failure:
                raise httpx.ConnectError("offline", request=req)
            return httpx.Response(200, json=answer)

        client = PublicJobClient(
            clock=lambda: now, transport=httpx.MockTransport(handler)
        )
        assert (await client.check(KEY)).state == "disabled"
        assert not calls
        with pytest.raises(ValueError):
            await client.check("https://example.org/private?token=secret")
        client.enabled = True
        first = await client.check(KEY)
        assert first.state == "checked"
        assert first.job.status == "open"
        first.job.conflicts.clear()
        cached = await client.check(KEY)
        assert cached.job.conflicts and len(calls) == 1
        answer["catalog_revision"] = 3
        assert (await client.check(KEY, refresh=True)).previous_revision == 2
        assert len(calls) == 2
        answer["catalog_revision"] = 2
        assert (await client.check(KEY, refresh=True)).revision_reset
        failure = True
        now += timedelta(seconds=31)
        result = await client.check(KEY)
        assert result.state == "unavailable" and result.job is None
        client.enabled = False
        assert (await client.check(KEY)).state == "disabled"
        assert len(calls) == 4

    asyncio.run(scenario())


def test_expiry_without_revision_and_unknown():
    async def scenario():
        now = datetime(2026, 12, 12, 7, 59, 59, tzinfo=UTC)
        answer = json.loads(FIXTURE.read_text())
        answer["evaluated_at"] = "2026-12-12T07:59:59Z"
        calls = []

        def handler(req):
            calls.append(req)
            return httpx.Response(200, json=answer)

        client = PublicJobClient(
            enabled=True, clock=lambda: now, transport=httpx.MockTransport(handler)
        )
        assert (await client.check(KEY)).job.status == "open"
        now += timedelta(seconds=1)
        answer["evaluated_at"] = "2026-12-12T08:00:00Z"
        answer["sources"][0]["fresh"] = False
        answer["next_expiry"] = "2026-12-12T09:00:00Z"
        result = await client.check(KEY)
        assert result.job.catalog_revision == 2 and len(calls) == 2
        now += timedelta(hours=1)
        answer["evaluated_at"] = "2026-12-12T09:00:00Z"
        for source in answer["sources"]:
            source["fresh"] = False
        answer.update(status="unknown", next_expiry=None, conflicts={})
        answer["provenance"] = {field: [] for field in answer["provenance"]}
        answer["fields"] = dict(hiring_region=None, work_mode=None, title=None)
        assert (await client.check(KEY)).job.status == "unknown"
        answer.update(recognized=False, canonical_url=None, fingerprint=None,
                      job_revision=None, sources=[])
        assert (await client.check(KEY, refresh=True)).state == "unknown"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "mutation", ["wrong-id", "extra", "expired", "redirect", "oversize", "rate-limit", "bad-proof"]
)
def test_fail_closed(mutation):
    async def scenario():
        answer = json.loads(FIXTURE.read_text())
        if mutation == "wrong-id":
            answer["fingerprint"] = "job_" + "f" * 64
        elif mutation == "extra":
            answer["private_score"] = 100
        elif mutation == "expired":
            answer["next_expiry"] = "2026-12-10T11:00:00Z"

        elif mutation == "bad-proof":
            answer["provenance"]["status"] = [answer["sources"][0]["url"]]

        def handler(req):
            if mutation == "rate-limit":
                return httpx.Response(429)
            if mutation == "redirect":
                return httpx.Response(302, headers={"location": "https://example.com"})
            if mutation == "oversize":
                return httpx.Response(200, content=b"x" * (256 * 1024 + 1))
            return httpx.Response(200, json=answer)

        client = PublicJobClient(
            enabled=True, clock=lambda: datetime(2026, 12, 10, 12, tzinfo=UTC),
            transport=httpx.MockTransport(handler),
        )
        result = await client.check(KEY)
        assert result.state == "unavailable" and result.job is None

    asyncio.run(scenario())
