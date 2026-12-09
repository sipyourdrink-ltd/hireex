"""PDF text extraction via ``pypdf``.

Pure-Python, no system deps. The extractor is tolerant to malformed
pages: a single bad page does not bubble up — we log it and continue so
a mostly-valid CV still lands in the LLM.
"""

from __future__ import annotations

import io
import logging

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from core.extractors.errors import ExtractionError

log = logging.getLogger(__name__)


def extract_pdf(data: bytes) -> str:
    """Decode ``data`` as PDF bytes and return the concatenated text.

    Args:
        data: Raw PDF bytes (as read from an ``UploadFile``).

    Returns:
        Newline-joined page text. Empty string on a totally unreadable
        file — the caller should surface a user-facing warning rather
        than a 500.

    Raises:
        ExtractionError: The bytes are not a parseable PDF stream.
    """
    try:
        reader = PdfReader(io.BytesIO(data))
    except (PyPdfError, ValueError, OSError) as exc:
        raise ExtractionError(f"failed to parse PDF: {exc}") from exc

    pages: list[str] = []
    for index, page in enumerate(reader.pages):
        try:
            text = page.extract_text() or ""
        except (PyPdfError, ValueError, KeyError) as exc:
            log.warning("pdf_page_extract_failed index=%d err=%s", index, exc)
            continue
        if text.strip():
            pages.append(text)
    return "\n\n".join(pages).strip()
