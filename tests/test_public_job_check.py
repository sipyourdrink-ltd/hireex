"""Synthetic contract tests; no DB, provider, credentials or real network."""
import asyncio
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from domain.public_job_check import PublicJobClient

FIXTURE = Path(__file__).parents[1] / "docs/examples/catalog-check.json"
KEY = json.loads(FIXTURE.read_text())["fingerprint"]


def replay(document, at, *options):
    return subprocess.check_output(
        [sys.executable, "-m", "domain.job_card", str(document), "--at", at, *options],
        cwd=FIXTURE.parents[2], text=True,
    )


def test_expired_text_card_preserves_last_check_and_quotes():
    document = FIXTURE.with_name("job-check.json")
    output = replay(document, "2026-12-13T00:00:00Z", "--text")
    assert "Status: unknown" in output
    assert "Last checked: 2026-12-10T09:00:00+00:00" in output
    assert "Evaluated at: 2026-12-13T00:00:00+00:00" in output
    sources = [line for line in output.splitlines() if "[expired]" in line]
    assert len(sources) == len(json.loads(document.read_text())["observations"])
    assert any("board-a.example.com" in line and "Remote worldwide" in line for line in sources)
    assert any("careers.example.com" in line and "US only" in line for line in sources)
    assert "Conflict hiring_region" not in output


def test_text_card_distinguishes_missing_future_and_superseded_checks(tmp_path):
    url = "https://careers.example.com/jobs/1"
    document = tmp_path / "job.json"
    document.write_text(json.dumps({"canonical_url": url}))
    at = "2026-12-10T12:00:00Z"
    assert "Last checked: unknown" in replay(document, at, "--text")
    observations = [
        {"source": url, "kind": "employer", "field": "status", "value": value,
         "quote": value, "observed_at": f"2026-12-10T{hour}:00:00Z"}
        for hour, value in (("09", "open"), ("11", "closed"), ("13", "open"))
    ]
    document.write_text(json.dumps({"canonical_url": url, "observations": observations}))
    output = replay(document, at, "--text")
    assert "Status: closed" in output
    assert "Last checked: 2026-12-10T11:00:00+00:00" in output
    for label, hour in (("superseded", "09"), ("current", "11"), ("future", "13")):
        assert any(f"[{label}]" in line and f"T{hour}:" in line for line in output.splitlines())


def test_offline_claim_lookup_reports_the_field_and_only_matching_sources():
    document = FIXTURE.with_name("job-check.json")
    at = "2026-12-10T12:00:00Z"
    card = json.loads(replay(document, at))
    key = next(row["claim_fingerprint"] for row in card["sources"]
               if row["kind"] == "employer" and row["field"] == "hiring_region")
    assert key == "claim_99a6cead2daeeb6b14ac4f3836855a0615a8efe8a43807e19ebe50c7253b6eff"
    found = json.loads(replay(document, at, "--claim", key))
    assert found["recognized"] and found["fingerprint"] == card["fingerprint"]
    assert found["resolved_value"] == "US" and found["conflicts"] == card["conflicts"]
    assert [row["quote"] for row in found["sources"]] == ["US only"]
    assert found["last_checked"] == "2026-12-10T09:00:00+00:00"
    expired = json.loads(replay(document, "2026-12-13T00:00:00Z", "--claim", key))
    assert expired["recognized"] and expired["sources"][0]["freshness"] == "expired"
    assert expired["resolved_value"] is None and expired["conflicts"] == {}
    assert expired["last_checked"] == found["last_checked"]


def test_claim_rechecks_keep_identity_and_other_jobs_or_deleted_claims_do_not_match():
    from domain.job_card import Observation, resolve

    at = datetime(2026, 12, 10, 12, tzinfo=UTC)
    job = "https://careers.example.com/jobs/1"
    old = Observation(field="status", value="closed", quote="closed", source=job,
                      kind="employer", observed_at=at - timedelta(hours=2))
    recent = old.model_copy(update={"observed_at": at - timedelta(hours=1), "ttl_seconds": 3600})
    reopened = old.model_copy(update={"value": "open", "quote": "open", "observed_at": at})
    key = resolve(job, [old], at=at)["sources"][0]["claim_fingerprint"]
    history = [reopened, recent, old]
    current = resolve(job + "?utm_source=example", history, at=at, claim_fingerprint=key)
    assert current["recognized"] and current["resolved_value"] == "open"
    assert [r["freshness"] for r in current["sources"]] == ["superseded", "expired"]
    assert {r["claim_fingerprint"] for r in current["sources"]} == {key}
    assert current["last_checked"] == recent.observed_at.isoformat()
    for url, rows in ((job + "2", history), (job, [reopened]), (job, [])):
        missing = resolve(url, rows, at=at, claim_fingerprint=key)
        assert not missing["recognized"] and missing["sources"] == []
        assert missing["last_checked"] is None and missing["resolved_value"] is None
        assert missing["conflicts"] == {}
    with pytest.raises(ValueError):
        resolve(job, history, at=at, claim_fingerprint="invalid")


def test_structured_ats_terms_survive_without_prose_or_a_known_pay_period():
    from dataclasses import replace
    from unittest.mock import Mock

    from domain.job_card import listing_observations, resolve
    from domain.sources.ats import LeverAdapter
    from domain.sources.base import SourceRuntime

    now = datetime(2026, 12, 10, 12, tzinfo=UTC)
    url = "https://jobs.lever.co/example/role-42"
    item = LeverAdapter(Mock(spec=SourceRuntime))._posting({
        "id": "role-42", "text": "Platform Engineer", "hostedUrl": url,
        "descriptionPlain": "Build and operate reliable services.", "workplaceType": "hybrid",
        "salaryRange": {"min": 120000, "max": 150000, "currency": "USD",
                        "interval": "per-year-salary"},
    }, "example", now)
    assert item is not None
    observations = listing_observations(item, from_adapter=True)
    mirror = replace(item, source="remoteok", url="https://remoteok.com/jobs/example-42",
                     description="The salary is EUR 100,000 per year.", work_type=None,
                     salary_min=None, salary_max=None, salary_currency=None, salary_period=None)
    card = resolve(url, [*observations, *listing_observations(mirror, from_adapter=True)], at=now)
    salary = "USD 120,000.00–150,000.00 per year"
    assert card["fields"] == {"work_mode": "hybrid", "salary": salary}
    assert set(card["conflicts"]["salary"]) == {salary, "EUR 100,000 per year"}
    for description in (
        "We provide equipment stipends of USD 1,500.",
        "We cover home-office allowances of USD 1,500.",
        "We offer a USD 2,000 signing bonus.",
    ):
        benefit_only = replace(mirror, description=description)
        assert not any(r.field == "salary" for r in listing_observations(benefit_only))
    for description in ("Base salary $120k–$150k/year.", "Base pay USD 120000–150000 annually."):
        equivalent = replace(mirror, description=description)
        rows = listing_observations(equivalent, from_adapter=True)
        assert any(r.field == "salary" and r.value in description for r in rows)
        checked = resolve(url, [*observations, *rows], at=now)
        assert checked["fields"]["salary"] == salary
        assert "salary" not in checked["conflicts"]
    different_period = replace(item, description="Base salary $120k–$150k a month.")
    checked = resolve(url, listing_observations(different_period, from_adapter=True), at=now)
    assert set(checked["conflicts"]["salary"]) == {salary, "$120k–$150k a month"}
    assert "salary" not in checked["fields"]
    for description in (
        "Benefits include a USD 2,000 signing bonus.",
        "Signing bonus: USD 2,000.",
        "A USD 2,000 one-time signing bonus is offered.",
        "Salary USD 120,000–150,000 per year plus USD 2,000 signing bonus.",
        "The training budget is USD 4,000.",
        "Base salary is between USD 120,000 and USD 150,000 per year.",
        "Base salary is between USD 120,000 and 150,000 per year.",
        "Salary budget: USD 120,000–150,000 per year.",
        "Base pay USD 120,000–150,000 per year.",
    ):
        mixed = replace(item, description=description)
        rows = listing_observations(mixed, from_adapter=True)
        checked = resolve(url, rows, at=now)
        assert checked["fields"]["salary"] == salary
        assert "salary" not in checked["conflicts"]
    for description in (
        "Base salary EUR 115,000 per year.",
        "The salary budget for this role is EUR 115,000 per year.",
        "Signing bonus: USD 2,000. Base salary EUR 115,000 per year.",
        "Signing bonus: USD 2,000 and base salary EUR 115,000 per year.",
        "Base salary EUR 115,000 per year, plus a USD 2,000 bonus.",
    ):
        conflicting = replace(item, description=description)
        rows = listing_observations(conflicting, from_adapter=True)
        checked = resolve(url, rows, at=now)
        assert set(checked["conflicts"]["salary"]) == {salary, "EUR 115,000 per year"}
        assert "salary" not in checked["fields"]
    between = "EUR 115,000 and 135,000 per year"
    rows = listing_observations(
        replace(item, description="Salary is between " + between + "."), from_adapter=True,
    )
    assert set(resolve(url, rows, at=now)["conflicts"]["salary"]) == {salary, between}
    for row in observations:
        assert row.kind == "employer" and row.source == url and row.observed_at == now
        assert row.quote.startswith("Structured posting field")
    for low, high, expected in (
        (item.salary_min, None, "from USD 120,000.00"),
        (None, item.salary_max, "up to USD 150,000.00"),
    ):
        sparse = replace(item, salary_min=low, salary_max=high, salary_period=None)
        rows = listing_observations(sparse, from_adapter=True)
        assert resolve(url, rows, at=now)["fields"]["salary"] == expected
        quoted = replace(sparse, description=f"Base pay {expected.replace('.00', '')}.")
        checked = resolve(url, listing_observations(quoted, from_adapter=True), at=now)
        assert checked["fields"]["salary"] == expected and "salary" not in checked["conflicts"]
    assert not listing_observations(item)  # Merged historical fields have no source receipt.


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
