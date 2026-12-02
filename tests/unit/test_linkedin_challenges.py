"""Unit tests for :mod:`core.sources.linkedin.challenges`."""

from __future__ import annotations

import pytest

from core.sources.linkedin.challenges import (
    CHALLENGE_BODY_MARKERS,
    CHALLENGE_URL_MARKERS,
    LinkedInChallengeError,
    detect_challenge_from_url_or_body,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/checkpoint/lg/login-submit",
        "https://www.linkedin.com/checkpoint/challenge/AgEi…",
        "https://www.linkedin.com/authwall?trk=…",
        "https://www.linkedin.com/signup?session_redirect=…",
    ],
)
def test_detect_challenge_url_positive(url: str) -> None:
    err = detect_challenge_from_url_or_body(url)
    assert err is not None
    assert isinstance(err, LinkedInChallengeError)
    assert err.url == url


@pytest.mark.parametrize(
    "body",
    [
        "We detected unusual activity on your account.",
        "Please verify your identity to continue.",
    ],
)
def test_detect_challenge_body_positive(body: str) -> None:
    err = detect_challenge_from_url_or_body(
        "https://www.linkedin.com/feed/",
        body=body,
        status=200,
    )
    assert err is not None
    assert err.status == 200


def test_detect_challenge_negative_clean_url_and_body() -> None:
    assert (
        detect_challenge_from_url_or_body(
            "https://www.linkedin.com/feed/",
            body="Welcome back",
            status=200,
        )
        is None
    )


def test_detect_challenge_negative_empty() -> None:
    assert detect_challenge_from_url_or_body("", body=None) is None


def test_challenge_error_attributes() -> None:
    err = LinkedInChallengeError(
        reason="checkpoint",
        url="https://x/checkpoint/",
        status=302,
    )
    assert err.reason == "checkpoint"
    assert err.url == "https://x/checkpoint/"
    assert err.status == 302
    assert "checkpoint" in str(err)


def test_challenge_markers_are_non_empty() -> None:
    assert CHALLENGE_URL_MARKERS
    assert CHALLENGE_BODY_MARKERS
    assert all(isinstance(m, str) and m for m in CHALLENGE_URL_MARKERS)
    assert all(isinstance(m, str) and m for m in CHALLENGE_BODY_MARKERS)


def test_detect_challenge_url_is_case_insensitive() -> None:
    err = detect_challenge_from_url_or_body(
        "https://www.linkedin.com/CHECKPOINT/lg/login-submit",
    )
    assert err is not None


def test_detect_challenge_body_is_case_insensitive() -> None:
    err = detect_challenge_from_url_or_body(
        "https://www.linkedin.com/feed/",
        body="Unusual Activity detected on this login.",
    )
    assert err is not None
