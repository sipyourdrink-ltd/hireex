import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from threading import Thread

import httpx
import pytest
from tools.catalog_fixture import fixture_server

from domain.vacancy_catalog import VacancyCatalog, fingerprint

CARD = json.loads((Path(__file__).parents[1] / "docs/examples/catalog-check.json").read_text())
AT = datetime.fromisoformat(CARD["evaluated_at"])
KEY = CARD["fingerprint"]


def test_identity_and_cache() -> None:
    calls = []

    def serve(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        assert json.loads(request.content) == {"lookup": KEY}
        calls.append(request)
        return httpx.Response(200, json=CARD)

    client = VacancyCatalog(transport=httpx.MockTransport(serve))
    try:
        answer = client.lookup(CARD["canonical_url"] + "?utm_source=private", now=AT)
        assert answer["result"]["conflicts"]["hiring_region"] == ["US", "worldwide"]
        answer["result"]["status"] = "closed"
        assert client.lookup(KEY, now=AT)["result"]["status"] == "open"
        assert len(calls) == 1
        client.forget(KEY)
        client.lookup(KEY, now=AT)
        client.lookup(KEY, now=AT + timedelta(seconds=30))
        assert len(calls) == 3
        assert fingerprint(CARD["canonical_url"] + "?jobId=1") != KEY
    finally:
        client.close()


@pytest.mark.parametrize(
    ("status", "state"),
    [(429, "rate_limited"), (503, "unavailable"), (404, "unavailable"), (302, "unavailable")],
)
def test_absence_cannot_close(status: int, state: str) -> None:
    client = VacancyCatalog(transport=httpx.MockTransport(lambda r: httpx.Response(status)))
    assert client.lookup(KEY, now=AT) == {"state": state, "status": "unknown", "recognized": False}
    client.close()


def test_failed_refresh_discards_cached_answer() -> None:
    calls = []

    def serve(request: httpx.Request) -> httpx.Response:
        if calls:
            raise httpx.ConnectError("offline")
        calls.append(request)
        return httpx.Response(200, json=CARD)

    client = VacancyCatalog(transport=httpx.MockTransport(serve))
    assert client.lookup(KEY, now=AT)["state"] == "current"
    assert client.lookup(KEY, now=AT, refresh=True)["state"] == "unavailable"
    assert client.lookup(KEY, now=AT)["status"] == "unknown"
    client.close()


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({"next_expiry": None, "sources": []}, "withdrawn"),
        ({"next_expiry": AT.isoformat()}, "stale"),
        ({"fingerprint": "job_" + "f" * 64}, "wrong_role"),
        ({"recognized": False}, "unknown"),
        ({"status": "hiring_signal"}, "invalid_response"),
    ],
)
def test_expiry_and_identity(changes: dict, state: str) -> None:
    client = VacancyCatalog(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={**CARD, **changes}))
    )
    assert client.lookup(KEY, now=AT)["state"] == state
    client.close()


def test_no_change_does_not_extend_ttl() -> None:
    now = datetime.now(AT.tzinfo)

    def serve(request: httpx.Request) -> httpx.Response:
        payload = {**CARD, "evaluated_at": now.isoformat(), "next_expiry": now.isoformat()}
        if request.url.path.endswith("job_changes"):
            assert json.loads(request.content) == {"lookup": KEY, "since_revision": 2}
            payload.update(changes=[], since_revision=2, next_since_revision=2, has_more=False)
        return httpx.Response(200, json=payload)

    client = VacancyCatalog(transport=httpx.MockTransport(serve))
    result = client.revisit(KEY, 2)
    assert result["history"]["result"]["changes"] == []
    assert result["current"]["state"] == "stale"
    client.close()


@contextmanager
def running_fixture(scenario: str):
    with fixture_server(0, scenario) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def test_loopback_catalog_offers_dated_claims_and_reopening() -> None:
    with running_fixture("open") as port:
        client = VacancyCatalog(port)
        try:
            assert client.lookup(KEY)["result"]["status"] == "open"
            comparison = client.lookup(KEY, operation="compare_public_claims")["result"]
            assert len(comparison["fresh_lineages"]) == 2
            assert comparison["conflicts"]["hiring_region"] == ["US", "worldwide"]
            assert comparison["sources"][0]["claims"]["hiring_region"] == "worldwide"
            revisit = client.revisit(KEY, 1)
            assert revisit["current"]["state"] == "current"
            change = revisit["history"]["result"]["changes"][0]
            assert change["facts"]["status"] == {"before": "closed", "after": "open"}
            assert client.revisit(KEY, 2)["history"]["result"]["changes"] == []
            assert client.lookup("job_" + "f" * 64)["state"] == "unknown"
        finally:
            client.close()
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
            private_payload = {"lookup": KEY, "profile": "x"}
            assert http.post("/v1/check_job", json=private_payload).status_code == 400
            assert http.post("/v1/import", json={"lookup": KEY}).status_code == 404


@pytest.mark.parametrize(("scenario", "fresh"), [("open", True), ("expired", False)])
def test_loopback_claim_uses_the_offline_identity_and_returns_only_public_facts(
    scenario: str, fresh: bool,
) -> None:
    from domain.job_card import JobCheck, resolve

    fixture = Path(__file__).parents[1] / "docs/examples/job-check.json"
    local = JobCheck.model_validate_json(fixture.read_bytes())
    card = resolve(local.canonical_url, local.observations, at=AT)
    source = next(row for row in card["sources"]
                  if row["field"] == "hiring_region" and row["kind"] == "employer")
    key = source["claim_fingerprint"]
    assert key == "claim_99a6cead2daeeb6b14ac4f3836855a0615a8efe8a43807e19ebe50c7253b6eff"
    with running_fixture(scenario) as port, httpx.Client(
        base_url=f"http://127.0.0.1:{port}", trust_env=False
    ) as http:
        response = http.post("/v1/check_claim", json={"lookup": key})
        assert response.status_code == 200
        claim = response.json()
        assert set(claim) == {
            "recognized", "synthetic", "fingerprint", "claim_fingerprint", "evaluated_at",
            "field", "value", "source", "kind", "fresh", "last_checked", "expires_at",
        }
        assert claim["recognized"] and claim["synthetic"] and claim["fresh"] is fresh
        assert (claim["fingerprint"], claim["claim_fingerprint"]) == (KEY, key)
        assert (claim["field"], claim["value"], claim["source"], claim["kind"]) == (
            "hiring_region", "US", CARD["canonical_url"], "employer",
        )
        checked, expires, evaluated = (datetime.fromisoformat(claim[field])
                                       for field in ("last_checked", "expires_at", "evaluated_at"))
        assert checked < expires and (checked <= evaluated < expires) is fresh
        missing = http.post("/v1/check_claim", json={"lookup": "claim_" + "f" * 64}).json()
        assert not missing["recognized"] and missing["last_checked"] is None
        assert missing["fingerprint"] is None and "source" not in missing
        assert http.post("/v1/check_claim", json={"lookup": key, "profile": "x"}).status_code == 400
        assert http.post("/v1/check_claim", json={"lookup": KEY}).status_code == 400
        assert http.post("/v1/check_job", json={"lookup": key}).status_code == 400


def test_withdrawn_catalog_claim_has_no_public_facts() -> None:
    key = "claim_99a6cead2daeeb6b14ac4f3836855a0615a8efe8a43807e19ebe50c7253b6eff"
    with running_fixture("withdrawn") as port, httpx.Client(
        base_url=f"http://127.0.0.1:{port}", trust_env=False
    ) as http:
        claim = http.post("/v1/check_claim", json={"lookup": key}).json()
    assert not claim["recognized"] and claim["last_checked"] is None
    assert "value" not in claim and "source" not in claim


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [("closed", "current"), ("expired", "stale"), ("withdrawn", "withdrawn"),
     ("rate-limited", "rate_limited"), ("unavailable", "unavailable")],
)
def test_loopback_catalog_availability(scenario: str, expected: str) -> None:
    with running_fixture(scenario) as port:
        client = VacancyCatalog(port)
        try:
            answer = client.lookup(KEY)
        finally:
            client.close()
    assert answer["state"] == expected
    expected_status = "closed" if scenario == "closed" else "unknown"
    assert answer.get("result", answer)["status"] == expected_status


def test_posting_identity_drops_only_known_tracking_parameters() -> None:
    from domain.job_card import public_link

    base = "https://jobs.example.org/careers"
    assert public_link(base + "?jobId=1") != public_link(base + "?jobId=2")
    assert public_link(base + "?gh_src=ref&jobId=1&utm_source=feed") == base + "?jobId=1"
    for params in ("job=123", "jobId=1&jobId=2", "role=456&jobId=1"):
        with pytest.raises(ValueError, match="ambiguous posting identity"):
            public_link(base + "?" + params)
