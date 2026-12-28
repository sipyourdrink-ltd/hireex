"""Compliance C-3 / RO-1: postings expose source name, original URL, link-back."""

from __future__ import annotations

from api.main import app
from api.schemas import JobRow
from core.sources import all_sources
from core.sources.attribution import SOURCE_NAMES


def _row(source: str, url: str | None) -> dict:
    return JobRow(
        id=1, role_title="Engineer", company_title="Acme", source=source, url=url
    ).model_dump()


def test_remoteok_posting_carries_followed_link_back() -> None:
    url = "https://remoteok.com/remote-jobs/1"
    body = _row("remoteok", url)
    assert body["source_name"] == "Remote OK"
    assert body["original_url"] == url
    assert body["attribution"] == {"name": "Remote OK", "url": url, "nofollow": False}


def test_remoteok_employer_url_is_withheld_from_legacy_responses() -> None:
    body = _row("remoteok", "https://example.org/apply")
    assert body["url"] is body["original_url"] is body["attribution"] is None


def test_other_sources_carry_name_and_url_only() -> None:
    url = "https://boards.example.com/acme/jobs/2"
    body = _row("greenhouse", url)
    assert body["source_name"] == "Greenhouse"
    assert body["original_url"] == url
    assert body["attribution"] is None


def test_every_shipped_source_has_a_display_name() -> None:
    assert set(all_sources()) == set(SOURCE_NAMES)
    assert set(SOURCE_NAMES.values()) == {"Greenhouse", "Lever", "Ashby", "Remote OK"}


def test_job_schema_in_openapi_has_attribution_fields() -> None:
    schema = app.openapi()["components"]["schemas"]["JobRow"]["properties"]
    for field in ("source", "source_name", "original_url", "attribution"):
        assert field in schema, field
