"""Read-only search brief for an owner's already projected first shortlist page."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

import pytest

from domain.search_brief import build_search_brief


def job(key: str = "one", **changes: Any) -> dict[str, Any]:
    return {
        "id": key,
        "title": "Platform engineer",
        "company": "Synthetic Systems",
        "source": "greenhouse",
        "url": f"https://jobs.example.test/{key}",
        "work_type": "onsite",
        "location": "Haifa",
        "salary_min": "30000.00",
        "salary_max": "41000.00",
        "salary_currency": "ILS",
        "salary_period": "month",
        "collected_at": "2026-12-01T09:00:00Z",
        "action": "open",
        "archived": False,
        "score": None,
        **changes,
    }


def page(*jobs: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {"page": 1, "page_size": 50, "items": list(jobs), "total": len(jobs), **changes}


def test_explicit_work_type_only_partitions_the_examined_window() -> None:
    source = page(
        job("unknown", score=99, work_type=None),
        job("office", score=98),
        job("hybrid", score=90, work_type="hybrid"),
        job("first", score=0, work_type="remote", location="United States"),
        job("second", work_type="remote", location="Worldwide"),
        page_size=5,
        total=12,
    )
    original = deepcopy(source)
    result = build_search_brief(source, work_type="remote")
    assert source == original and build_search_brief(source, work_type="remote") == result
    assert result["scope"] == "stored_open_jobs" and result["schema_version"] == 1
    assert (result["total"], result["examined"], result["remaining"]) == (12, 5, 7)
    assert result["excluded"] == 2 and result["uncertain"] == 1
    assert [x["id"] for x in result["items"]] == ["first", "second", "unknown"]
    assert [x["score"] for x in result["items"]] == [0, None, 99]
    assert result["items"][2]["needs_check"] == "verify_work_type"
    assert result["next_action"] == {"kind": "verify_location", "job_id": "first"}
    assert "office" not in json.dumps(result)


def test_no_preference_keeps_order_and_limits_output_without_inventing_filters() -> None:
    result = build_search_brief(page(job("a", work_type=None), job("b"), job("c"), job("d")))
    assert [x["id"] for x in result["items"]] == ["a", "b", "c"]
    assert result["examined"] == 4 and result["remaining"] == result["excluded"] == 0
    assert result["uncertain"] == 1
    assert result["next_action"] == {"kind": "verify_work_type", "job_id": "a"}


def test_an_unknown_mode_can_be_the_only_remaining_option() -> None:
    source = page(*(job(str(i)) for i in range(49)), job("unknown", work_type=None))
    result = build_search_brief(source, work_type="hybrid")
    assert (result["examined"], result["excluded"], result["uncertain"]) == (50, 49, 1)
    assert result["next_action"] == {"kind": "verify_work_type", "job_id": "unknown"}
    assert result["items"][0]["work_type"] is None


@pytest.mark.parametrize(
    ("source", "action"),
    [
        (page(), "check_history"),
        (page(job()), "review_constraints"),
        (page(job(), page_size=1, total=3), "check_more"),
    ],
)
def test_blockers_preserve_unknown_search_state(source: dict[str, Any], action: str) -> None:
    result = build_search_brief(source, work_type="remote")
    assert result["items"] == []
    assert result["next_action"] == {"kind": action, "job_id": None}


@pytest.mark.parametrize(
    ("changes", "action"),
    [
        ({"work_type": None}, "verify_work_type"),
        ({"work_type": "remote", "location": "Remote"}, "verify_location"),
        ({"location": None}, "verify_location"),
        ({"salary_period": None}, "verify_pay"),
        ({"salary_currency": None}, "verify_pay"),
        ({"salary_min": None}, "verify_pay"),
        ({"salary_max": None}, "verify_pay"),
        ({"work_type": "hybrid"}, "review_posting"),
    ],
)
def test_one_next_check_from_explicit_fields(changes: dict[str, Any], action: str) -> None:
    result = build_search_brief(page(job(**changes)))
    assert result["next_action"] == {"kind": action, "job_id": "one"}
    assert result["items"][0]["needs_check"] == action


def test_only_allowlisted_data_is_visible_with_unicode_preserved() -> None:
    row = job(
        title="מפתחת תוכנה",
        company="Синтетика",
        description="private",
        user_id="private",
        raw_score=33,
        profile="private",
        evaluation="private",
    )
    result = build_search_brief(page(row, query="private"), work_type="onsite")
    card = result["items"][0]
    assert "private" not in json.dumps(result)
    assert "raw_score" not in card and "evaluation" not in card
    for key in ("title", "company", "source", "url", "salary_period", "salary_min", "collected_at"):
        assert card[key] == row[key]


@pytest.mark.parametrize(
    ("source", "credit", "expected"),
    [
        ("greenhouse", "Greenhouse board Example", "Greenhouse board Example"),
        ("ashby", "Ashby board acme.example", "Ashby board acme.example"),
        ("lever", "Lever board private-board", "Lever"),
        ("greenhouse", "Greenhouse board Example/private", "Greenhouse"),
        ("airtable", "Airtable shared view private-identifier", "Airtable shared view"),
        ("airtable", "Airtable shared view CSV", "Airtable shared view CSV"),
        ("jobicy", "private import note", "Jobicy"),
        ("custom", "https://private.example/credit", "custom"),
    ],
)
def test_review_credits_public_board_details_without_forwarding_private_source_text(
    source: str, credit: str, expected: str
) -> None:
    row = job(
        company="example", source=source, attribution=credit,
        url="https://jobs.example.test/acme.example/123",
    )
    result = build_search_brief(page(row))
    assert result["items"][0]["attribution"] == expected
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize(
    "url",
    [
        "javascript:private",
        "file:///private",
        "http:private",
        "https://private@jobs.example.test/",
        "https://jobs.example.test/?key=private",
        "https://jobs.example.test/#private",
        "https://jobs.example.test/\nprivate",
        "https://[private",
        "https://jobs.example.test:private",
    ],
)
def test_unsuitable_links_stay_local(url: str) -> None:
    result = build_search_brief(page(job(url=url)))
    assert result["items"][0]["id"] == "one" and result["items"][0]["url"] is None
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize(
    "source",
    [
        page(job(), total=0),
        page(job(), page=2),
        page(job(), page_size=51),
        page(job(), total=True),
        page(job(), job()),
        page(job(archived=True)),
        page(job(archived=0)),
        page(job(action="applied")),
        page(job(score=False)),
        page(job(score=float("nan"))),
        page(job(score=101)),
        page(job(work_type="flex")),
        page(job(collected_at="2026-12-01")),
        page(job(salary_max="20000")),
        page(job(title={"other": "private"})),
        page(job(id="")),
    ],
)
def test_invalid_input_does_not_leak_source_data(source: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="^invalid shortlist page$"):
        build_search_brief(source)


def test_demo_is_not_a_real_opportunity() -> None:
    synthetic = job("fake", source="demo-seed", work_type=None)
    only = build_search_brief(page(synthetic))
    assert not only["items"]
    assert only["next_action"] == {"kind": "demo_only", "job_id": None}
    mixed = build_search_brief(page(synthetic, job(
        "real", source="remoteok", url="https://remoteok.com/remote-jobs/1"
    )))
    assert mixed["excluded"] == mixed["synthetic_excluded"] == 1
    assert mixed["uncertain"] == 0
    assert mixed["items"][0]["attribution"] == "Remote OK"
    assert mixed["next_action"]["job_id"] == "real"


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("https://jobs.example.test/careers?gh_jid=42", None),
        ("https://jobs.example.test/careers?id=42&lang=en", None),
        (
            "https://jobs.example.test/careers?utm_source=a&id=42&gh_src=b&tracking=c",
            "https://jobs.example.test/careers?id=42",
        ),
        (
            "https://jobs.example.test/roles/42?utm_medium=a",
            "https://jobs.example.test/roles/42",
        ),
    ],
)
def test_links_with_a_query_string_survive_without_tracking(url: str, shown: str | None) -> None:
    result = build_search_brief(page(job(url=url)))
    assert result["items"][0]["url"] == (shown or url)


@pytest.mark.parametrize(
    ("source", "query"),
    [
        ("airtable", "id=42"),
        ("custom-feed", "id=42"),
        ("greenhouse", "id=42&token=x"),
        ("greenhouse", "id=42&X-Amz-Signature=x"),
        ("greenhouse", "id=42&api%5Fkey=x"),
        ("greenhouse", "id=42&sid=x"),
    ],
)
def test_a_link_that_may_be_private_is_not_shown(source: str, query: str) -> None:
    url = f"https://jobs.example.test/careers?{query}"
    result = build_search_brief(page(job(source=source, url=url)))
    assert result["items"][0]["url"] is None


@pytest.mark.parametrize("source", ["remoteok", "jobicy"])
def test_a_source_that_requires_a_link_is_not_shown_without_one(source: str) -> None:
    linked = build_search_brief(page(job(source=source, url=f"https://{source}.com/jobs/1")))["items"][0]
    assert linked["source"] == source and linked["url"]
    assert linked["attribution"] in {"Remote OK", "Jobicy"}
    result = build_search_brief(page(job(source=source, url=None)))
    assert result["items"] == [] and result["excluded"] == 1


def test_brief_excludes_a_remoteok_employer_link() -> None:
    result = build_search_brief(page(job(source="remoteok", url="https://example.org/apply")))
    assert result["items"] == [] and result["excluded"] == 1
