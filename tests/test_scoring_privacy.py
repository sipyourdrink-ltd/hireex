"""The scoring request carries what ranking needs, and nothing that identifies a person."""

from __future__ import annotations

from types import SimpleNamespace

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
