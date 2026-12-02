"""LinkedIn authentication-challenge detection.

When LinkedIn suspects automated traffic it redirects the caller to one of a
handful of checkpoint / challenge / authwall pages or serves an HTML body with
"unusual activity" copy.  The helpers here turn that signal into a typed
exception so callers do not have to re-discover the URL/body heuristics.

Used by :mod:`core.sources.linkedin.session` and, later, by the rate-limit +
retry-ladder code tracked under ticket T-301.
"""

from __future__ import annotations

CHALLENGE_URL_MARKERS: tuple[str, ...] = (
    "checkpoint/",
    "/challenge",
    "authwall",
    "/signup",
)
CHALLENGE_BODY_MARKERS: tuple[str, ...] = (
    "unusual activity",
    "verify your identity",
)


class LinkedInChallengeError(Exception):
    """LinkedIn served an authentication challenge instead of the real response.

    Attributes:
        reason: Short human-readable reason (e.g. ``"checkpoint"``).
        url: Final URL the caller landed on.
        status: HTTP status that accompanied the challenge (``0`` when unknown).
    """

    def __init__(self, reason: str, url: str, status: int = 0) -> None:
        self.reason = reason
        self.url = url
        self.status = status
        super().__init__(f"LinkedIn challenge ({reason}) at {url} [status={status}]")


def detect_challenge_from_url_or_body(
    url: str,
    body: str | None = None,
    status: int = 0,
) -> LinkedInChallengeError | None:
    """Return a :class:`LinkedInChallengeError` if the response looks like a challenge.

    Args:
        url: Final URL of the response (after redirects).
        body: Response body.  May be ``None`` when only headers are available.
        status: HTTP status code; purely informational, not used for detection.

    Returns:
        A ready-to-raise ``LinkedInChallengeError`` or ``None`` if nothing
        suspicious was found.
    """
    if url:
        lowered_url = url.lower()
        for marker in CHALLENGE_URL_MARKERS:
            if marker in lowered_url:
                return LinkedInChallengeError(
                    reason=marker.strip("/") or "challenge",
                    url=url,
                    status=status,
                )
    if body:
        lowered_body = body.lower()
        for marker in CHALLENGE_BODY_MARKERS:
            if marker in lowered_body:
                return LinkedInChallengeError(
                    reason=marker.replace(" ", "_"),
                    url=url,
                    status=status,
                )
    return None


__all__ = [
    "CHALLENGE_BODY_MARKERS",
    "CHALLENGE_URL_MARKERS",
    "LinkedInChallengeError",
    "detect_challenge_from_url_or_body",
]
