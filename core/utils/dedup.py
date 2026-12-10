"""Canonical job-id helper (T-310 / ADR-011).

Produces a deterministic 64-hex SHA256 digest over the triple
``(title, company, location)`` after NFKC normalization, Unicode
casefolding, and whitespace collapsing. The digest is used as the
``dedup_hash`` column on ``job_listings`` / ``job_scores`` and —
eventually (T-321) — as a persistent blacklist key.

Stdlib only; no external dependencies.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

__all__ = ["generate_job_id"]

_WS = re.compile(r"\s+")


def generate_job_id(title: str, company: str, location: str) -> str:
    """Return a canonical 64-hex SHA256 job id.

    The three input strings are each:

    1. Replaced with an empty string when ``None`` (defensive).
    2. NFKC-normalized (compatibility-equivalent characters collapse).
    3. Casefolded (aggressive, Unicode-aware lowercase).
    4. Whitespace-collapsed (runs of whitespace become a single space,
       leading/trailing stripped).

    The cleaned parts are joined with ``"|"`` and UTF-8 hashed.

    Args:
        title: Role title.
        company: Company / employer name.
        location: Job location string.

    Returns:
        Lowercase 64-character hex SHA256 digest.
    """
    raw = (title, company, location)
    parts = [unicodedata.normalize("NFKC", (p or "")).casefold() for p in raw]
    parts = [_WS.sub(" ", p).strip() for p in parts]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
