"""DOCX text extraction via ``python-docx``.

Pulls body paragraphs plus any table cells. Tables on CVs typically
encode experience rows, so we include them flattened rather than
dropping the content.
"""

from __future__ import annotations

import io
import zipfile

import docx  # type: ignore[import-not-found]
from docx.opc.exceptions import PackageNotFoundError  # type: ignore[import-not-found]

from core.extractors.errors import ExtractionError


def extract_docx(data: bytes) -> str:
    """Decode ``data`` as a ``.docx`` and return concatenated text.

    Args:
        data: Raw DOCX bytes (ZIP container).

    Returns:
        Newline-joined paragraph + table-cell text.

    Raises:
        ExtractionError: The bytes are not a parseable .docx package.
    """
    # ``docx.Document`` raises ``zipfile.BadZipFile`` on non-zip input
    # and ``PackageNotFoundError`` when the zip lacks the OPC parts.
    try:
        document = docx.Document(io.BytesIO(data))
    except (PackageNotFoundError, zipfile.BadZipFile, ValueError, OSError) as exc:
        raise ExtractionError(f"failed to parse DOCX: {exc}") from exc

    lines: list[str] = []
    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if text:
            lines.append(text)
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                lines.append(" | ".join(cells))
    return "\n".join(lines).strip()
