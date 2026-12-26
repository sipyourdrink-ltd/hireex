"""The scoring request carries what ranking needs, and nothing that identifies a person."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from domain.profile import CandidateProfile
from domain.scoring import build_score_request, profile_text

_PROFILE = CandidateProfile(
    full_name="Dana Exampleson",
    headline="Dana Exampleson - backend engineer",
    seniority="senior",
    role_titles=["Backend Engineer"],
    locations=["Haifa, Israel"],
    work_modes=["remote"],
    skills=["Python", "ASP.NET", "Node.js", "dana@example.test"],
    summary=(
        "Dana built APIs from 2015 - 2024 for 1200000 users. "
        "Mail dana@example.test, call +972 54-123-4567 or (054) 123-4567, see "
        "https://example.test/dana, www.example.test and linkedin.com/in/exampleson."
    ),
    salary={"minimum": 100000, "maximum": 150000, "currency": "USD", "period": "year"},
    dealbreakers=["gambling"],
)

_IDENTIFYING = (
    "Dana",
    "Exampleson",
    "exampleson",
    "full_name",
    "example.test",
    "54-123-4567",
    "123-4567",
    "linkedin.com",
)


def _posting() -> SimpleNamespace:
    return SimpleNamespace(
        title="Engineer", company="Acme", location="Remote", description="Python"
    )


def test_score_request_has_no_name_and_no_contact_detail() -> None:
    request = build_score_request(_PROFILE, _posting())
    sent = "\n".join(message.content for message in request.messages)

    for value in _IDENTIFYING:
        assert value not in sent, value


def test_score_request_keeps_what_ranking_needs() -> None:
    sent = profile_text(_PROFILE)

    for value in (
        "backend engineer",
        "senior",
        "Haifa, Israel",
        "ASP.NET",
        "Node.js",
        "2015 - 2024",
        "1200000",
        "100000",
        "gambling",
    ):
        assert value in sent, value


@pytest.mark.parametrize(
    "dates",
    [
        "01.2019-05.2020",
        "2019-01 2020-05",
        "2019-01 - 2020-05",
        "(03/2018 \u2013 11/2021)",
        "12.03.2019-05.04.2020",
        "2015 - 2019 2020 - 2024",
    ],
)
def test_employment_dates_survive(dates: str) -> None:
    sent = profile_text(CandidateProfile(summary=f"Acme, {dates}, backend."))

    assert dates in sent


@pytest.mark.parametrize(
    "phone",
    [
        "054-123-4567",
        "0541234567",
        "03 1234 5678",
        "(054) 123-4567",
        "+44 20 7946 0958",
        "8 (916) 123-45-67",
        "050-2019-2020",
    ],
)
def test_phone_numbers_are_still_removed(phone: str) -> None:
    sent = profile_text(CandidateProfile(summary=f"2019-01 2020-05 {phone} call"))

    assert phone not in sent
    assert "2019-01 2020-05" in sent
