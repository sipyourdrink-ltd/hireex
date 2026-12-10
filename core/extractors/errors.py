"""Error types for :mod:`core.extractors`.

Pulled out of :mod:`dispatcher` so the per-format extractor modules can
``from core.extractors.errors import ExtractionError`` at module scope
without creating a circular import with the dispatcher.
"""

from __future__ import annotations


class ExtractionError(Exception):
    """Raised when an extractor cannot parse the given bytes."""


class UnsupportedFileError(Exception):
    """Raised when the dispatcher sees a suffix / mime it does not handle."""
