"""Remote OK posting links shared by both collectors and stored job views."""

import re

# Keep the pattern portable between Python and PostgreSQL. A posting has one
# slug or ID after the board path, never a feed, a redirect or an employer URL.
POSTING_PATTERN = (
    r"(?i)^https://remoteok[.]com/(remote-jobs|jobs)/"
    r"[a-z0-9_-]+([.][a-z0-9_-]+)*/?([?#][^\s\\]*)?$"
)


def posting_url(value: object) -> str | None:
    """Return the original backlink unchanged, or reject the entire posting."""
    if isinstance(value, str) and re.fullmatch(POSTING_PATTERN, value):
        return value
    return None
