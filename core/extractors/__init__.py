"""Resume text extractors.

One tiny module per supported format (:mod:`pdf`, :mod:`docx`, :mod:`txt`,
:mod:`md`) plus a :func:`extract_text` dispatcher that picks by filename
suffix, with a mime hint as a tiebreaker. All extractors return ``str``;
binary / unknown formats raise :class:`UnsupportedFileError`.

Keep the extractors pure: no network, no disk. They accept bytes in and
return a decoded string so the caller (``/api/settings/auto_profile``)
can enforce its own concat / truncation policy.
"""

from __future__ import annotations

from core.extractors.dispatcher import (
    MAX_TOTAL_CHARS,
    SUPPORTED_SUFFIXES,
    concat_with_limit,
    extract_text,
)
from core.extractors.errors import ExtractionError, UnsupportedFileError

__all__ = [
    "MAX_TOTAL_CHARS",
    "SUPPORTED_SUFFIXES",
    "ExtractionError",
    "UnsupportedFileError",
    "concat_with_limit",
    "extract_text",
]
