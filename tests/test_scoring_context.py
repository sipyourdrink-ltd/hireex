"""Scoring keeps a posted work arrangement, a salary floor and unknowns distinct."""

from __future__ import annotations

import json
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
from typing import Any

import pytest

from domain.profile import CandidateProfile, SalaryExpectation, sanitize_profile
from domain.scoring import build_score_request, parse_model_output, posting_text, profile_text
from domain.scoring_context import assess_terms, scoring_evidence_text


def _posting(**override: Any) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            "title": "Platform Engineer",
            "company": "Example Lab",
            "location": "Example City",
            "description": "Build services with Python.",
            "work_type": "remote",
            "salary_min": Decimal("145000.00"),
            "salary_max": Decimal("160000.00"),
            "salary_currency": "USD",
            "salary_period": "year",
            **override,
        }
    )


def _profile(**override: Any) -> CandidateProfile:
    return CandidateProfile.model_validate(
        {
            "work_modes": ["remote", "hybrid"],
            "skills": ["Python"],
            "salary": {"minimum": 120000, "currency": "USD", "period": "year"},
            **override,
        }
    )


def test_canonical_terms_change_only_the_scoring_evidence() -> None:
    good = _posting()
    poor = _posting(work_type="onsite", salary_max=85000, salary_min=75000)
    raw = posting_text(good)
    assert raw == posting_text(poor)
    first = scoring_evidence_text(raw, good)
    second = scoring_evidence_text(raw, poor)
    assert first.startswith(raw) and second.startswith(raw)
    assert first != second
    assert "160000" in first and "85000" in second
    assert first == scoring_evidence_text(raw, _posting(salary_max=160000))
    empty = SimpleNamespace()
    assert scoring_evidence_text(raw, empty) == raw


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, True),
        ({"salary_min": 120000, "salary_max": 120000}, True),
        ({"salary_min": 75000, "salary_max": 85000}, False),
        ({"salary_min": 95000, "salary_max": 120000}, None),
        ({"salary_min": None, "salary_max": 119999}, False),
        ({"salary_min": None, "salary_max": 140000}, None),
        ({"salary_min": 121000, "salary_max": None}, True),
        ({"salary_min": 92000, "salary_max": None}, None),
        ({"salary_min": None, "salary_max": None, "salary_currency": None}, None),
        ({"salary_min": 80000, "salary_max": 85000, "salary_currency": "EUR"}, None),
        ({"salary_min": 80, "salary_max": 90, "salary_period": "hour"}, None),
        ({"salary_min": 7000, "salary_max": 8500, "salary_period": None}, None),
        ({"salary_min": 7000, "salary_max": 8500, "salary_period": "month"}, False),
        ({"salary_min": 10000, "salary_max": 12000, "salary_period": "month"}, True),
    ],
)
def test_salary_floor_requires_comparable_disclosed_bounds(
    changes: dict[str, Any],
    expected: bool | None,
) -> None:
    result = next(
        term for term in assess_terms(_profile(), _posting(**changes)) if term.kind == "requirement"
    )
    assert result.met is expected
    assert result.note


def test_hourly_floor_uses_hourly_evidence_and_monthly_floor_uses_annual_bounds() -> None:
    hourly = _profile(salary=SalaryExpectation(minimum=90, currency="USD", period="hour"))
    monthly = _profile(salary=SalaryExpectation(minimum=11000, currency="USD", period="month"))
    assert (
        assess_terms(hourly, _posting(salary_period="hour", salary_min=60, salary_max=75))[0].met
        is False
    )
    assert assess_terms(monthly, _posting(salary_min=100000, salary_max=115000))[0].met is False


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("remote", True),
        ("hybrid", True),
        ("onsite", False),
        (None, None),
    ],
)
def test_declared_work_modes_are_preferences(mode: str | None, expected: bool | None) -> None:
    terms = assess_terms(_profile(salary=None), _posting(work_type=mode))
    assert len(terms) == 1
    assert terms[0].kind == "preference"
    assert terms[0].met is expected


def test_absent_preferences_and_private_fields_produce_no_terms() -> None:
    profile = sanitize_profile({"skills": ["Python"], "psych_traits": {"work_modes": ["remote"]}})
    assert assess_terms(profile, _posting()) == ()


def test_runtime_old_cache_key_expires_for_a_posting_with_no_structured_terms() -> None:
    from app.services.scoring import posting_text_hash

    job = _posting(
        work_type=None, salary_min=None, salary_max=None, salary_currency=None, salary_period=None
    )
    old_digest = sha256(posting_text(job).encode("utf-8")).hexdigest()
    assert posting_text_hash(job) != old_digest
    assert posting_text_hash(job) == posting_text_hash(SimpleNamespace(**vars(job)))


def test_runtime_omitted_conditions_stay_unknown_even_when_model_marks_them_missing() -> None:
    profile = _profile(dealbreakers=["Mandatory weekend on-call"])
    job = _posting(
        work_type=None, salary_min=None, salary_max=None, salary_currency=None, salary_period=None
    )
    terms = assess_terms(profile, job)
    request = build_score_request(profile, job)
    data = json.loads(request.messages[1].content.split("VERIFIED_CRITERIA:\n", 1)[1])
    assert [item["met"] for item in data] == [None, None]
    payload = {
        "dimensions": dict.fromkeys(("skills", "seniority", "location", "compensation"), 7.0),
        "criteria": [
            {"name": term.name.upper(), "met": False, "note": "Model guess."} for term in terms
        ],
        "missing_requirements": [term.name for term in terms] + ["Required certification"],
        "reasoning": "Ask about the terms.",
        "tailoring": "Describe the service work.",
    }
    parsed = parse_model_output(
        json.dumps(payload),
        posting_text=posting_text(job),
        profile_text=profile_text(profile),
        verified_terms=terms,
    )
    assert [(item.name, item.met) for item in parsed.criteria] == [
        (terms[0].name, None),
        (terms[1].name, None),
    ]
    assert parsed.missing_requirements == ["Required certification"]


def test_runtime_request_and_cache_follow_the_same_source_as_quote_validation() -> None:
    from app.services.scoring import posting_text_hash

    profile = _profile()
    good = _posting()
    poor = _posting(work_type="onsite", salary_min=75000, salary_max=85000)
    good_request = build_score_request(profile, good)
    poor_request = build_score_request(profile, poor)
    source = scoring_evidence_text(posting_text(poor), poor)
    assert source in poor_request.messages[1].content
    assert good_request.messages[1].content != poor_request.messages[1].content
    assert posting_text_hash(good) != posting_text_hash(poor)
    criteria = assess_terms(profile, poor)
    payload = {
        "dimensions": dict.fromkeys(("skills", "seniority", "location", "compensation"), 7.0),
        "criteria": [{"name": "On-call rotation", "met": None, "note": "Ask the hiring team."}],
        "evidence": [{"source": "posting", "quote": "85000"}],
        "reasoning": "The range is disclosed.",
        "tailoring": "Discuss service reliability.",
    }
    parsed = parse_model_output(
        json.dumps(payload),
        posting_text=source,
        profile_text=profile_text(profile),
        verified_terms=criteria,
    )
    assert [(item.name, item.met) for item in parsed.criteria] == [
        (criteria[0].name, False),
        (criteria[1].name, False),
        ("On-call rotation", None),
    ]
    assert parsed.evidence[0].quote == "85000"
    assert [item.kind for item in parsed.criteria] == ["requirement", "preference", None]
    assert parsed.missing_requirements == [criteria[0].name]


@pytest.mark.parametrize("model_lists_floor", [False, True])
@pytest.mark.parametrize(
    ("low", "high", "floor_met"), [(75000, 85000, False), (145000, 160000, True)]
)
def test_runtime_verified_requirement_controls_missing_list_despite_model_output(
    model_lists_floor: bool,
    low: int,
    high: int,
    floor_met: bool,
) -> None:
    profile = _profile()
    job = _posting(work_type="onsite", salary_min=low, salary_max=high)
    salary, mode = assess_terms(profile, job)
    guesses = [salary.name.upper(), " " + salary.name + " "] if model_lists_floor else []
    payload = {
        "dimensions": dict.fromkeys(("skills", "seniority", "location", "compensation"), 7.0),
        "criteria": [
            {
                "name": salary.name,
                "met": not floor_met,
                "note": "The model made the opposite assessment.",
            }
        ],
        "missing_requirements": [*guesses, mode.name, "Required certification"],
        "reasoning": "Review the stated requirements.",
        "tailoring": "Discuss relevant services.",
    }
    parsed = parse_model_output(
        json.dumps(payload),
        posting_text=scoring_evidence_text(posting_text(job), job),
        profile_text=profile_text(profile),
        verified_terms=(salary, mode),
    )
    assert [(item.name, item.met) for item in parsed.criteria] == [
        (salary.name, floor_met),
        (mode.name, False),
    ]
    expected = [] if floor_met else [salary.name]
    assert parsed.missing_requirements == [*expected, "Required certification"]
