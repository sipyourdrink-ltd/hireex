import json
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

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


def test_posting_identity_drops_only_known_tracking_parameters() -> None:
    from domain.job_card import public_link

    base = "https://jobs.example.org/careers"
    assert public_link(base + "?jobId=1") != public_link(base + "?jobId=2")
    assert public_link(base + "?gh_src=ref&jobId=1&utm_source=feed") == base + "?jobId=1"
    for params in ("job=123", "jobId=1&jobId=2", "role=456&jobId=1"):
        with pytest.raises(ValueError, match="ambiguous posting identity"):
            public_link(base + "?" + params)
