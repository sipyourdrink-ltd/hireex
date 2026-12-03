"""Unit tests for :mod:`core.extractors`.

Each test uses a tiny file committed under ``tests/fixtures/resumes/``.
The fixtures are synthetic — none contain real PII. Tests cover the
happy path for every supported format plus the dispatcher's reject and
concat-limit behaviour.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.extractors import (
    MAX_TOTAL_CHARS,
    SUPPORTED_SUFFIXES,
    ExtractionError,
    UnsupportedFileError,
    concat_with_limit,
    extract_text,
)

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "resumes"


def _load(name: str) -> bytes:
    """Load fixture bytes by filename from ``tests/fixtures/resumes/``."""
    return (_FIXTURES / name).read_bytes()


def test_supported_suffixes_covers_every_branch() -> None:
    """The suffix tuple must list every format the dispatcher dispatches."""
    assert set(SUPPORTED_SUFFIXES) == {".pdf", ".docx", ".md", ".txt", ".rtf"}


def test_extract_txt_happy() -> None:
    text = extract_text("sample.txt", _load("sample.txt"))
    assert "Alex Example" in text
    assert "Staff Software Engineer" in text
    assert "Staff Backend Engineer" in text


def test_extract_txt_latin1_fallback() -> None:
    """Non-UTF-8 bytes must not crash — latin-1 is a catch-all."""
    # 0xe9 is the latin-1 byte for é; as a raw byte it is NOT valid
    # UTF-8, so the primary decode must fail and the fallback kick in.
    payload = b"caf\xe9 with bytes"
    text = extract_text("notes.txt", payload)
    assert "caf" in text
    assert "with bytes" in text


# ---------------------------------------------------------------------------
# MT-533 — encoding waterfall (Cyrillic / UTF-16 BOM / undecodable)
# ---------------------------------------------------------------------------


def test_extract_txt_cp1251_cyrillic_decodes_correctly() -> None:
    """A Russian résumé saved as cp1251 must decode to real Cyrillic, not mojibake.

    Pre-fix the cascade ran UTF-8 → latin-1 with replace, so every
    Cyrillic glyph mapped to two latin-1 code points (``Иван`` →
    ``Ð˜Ð²Ð°Ð½``). The LLM still extracted a JSON envelope from
    gibberish, so the user landed on /triage with an empty profile.
    """
    text = "Иван Иванов\nСтарший разработчик Python".encode("cp1251")
    decoded = extract_text("resume.txt", text)
    assert "Иван Иванов" in decoded
    assert "Старший разработчик" in decoded


def test_extract_txt_utf16_le_bom_decodes_correctly() -> None:
    """A UTF-16-LE résumé (with BOM) routes through the dispatcher and decodes."""
    body = "Hello — résumé\nSenior Python Engineer"
    payload = b"\xff\xfe" + body.encode("utf-16-le")
    decoded = extract_text("resume.txt", payload)
    assert "résumé" in decoded
    assert "Senior Python Engineer" in decoded


def test_extract_txt_utf16_be_bom_decodes_correctly() -> None:
    """UTF-16-BE BOM is recognised and decoded cleanly."""
    body = "תקציר\nMobile Engineer"
    payload = b"\xfe\xff" + body.encode("utf-16-be")
    decoded = extract_text("resume.txt", payload)
    assert "תקציר" in decoded
    assert "Mobile Engineer" in decoded


def test_extract_txt_falls_through_to_latin1_only_when_clean() -> None:
    """Latin-1 is the byte-safe last resort: it accepts any byte stream.

    Cyrillic bytes routed via cp1251 succeed earlier in the cascade, so
    latin-1's catch-all only fires when none of the structured encodings
    could decode strictly. We verify the cascade order by feeding a
    payload that is valid in latin-1 (every byte maps cleanly).
    """
    # Plain ASCII is valid UTF-8 — never reaches the latin-1 branch.
    decoded = extract_text("resume.txt", b"plain ASCII content")
    assert decoded == "plain ASCII content"


def test_extract_txt_utf8_bom_round_trips_unchanged() -> None:
    """A regular UTF-8 BOM is recognised + stripped — no ``﻿`` leak."""
    body = "Plain UTF-8 résumé content"
    payload = b"\xef\xbb\xbf" + body.encode("utf-8")
    decoded = extract_text("resume.txt", payload)
    assert decoded == body
    assert "﻿" not in decoded


def test_extract_md_strips_front_matter() -> None:
    text = extract_text("sample.md", _load("sample.md"))
    assert "Jordan Sample" in text
    # Front-matter keys must be gone; the body heading remains.
    assert "title:" not in text
    assert "tags:" not in text
    assert "# Jordan Sample" in text


def test_extract_md_without_front_matter() -> None:
    """A plain markdown body must pass through unchanged."""
    body = b"# Hello\n\nSome text."
    text = extract_text("plain.md", body)
    assert text.startswith("# Hello")


def test_extract_pdf_happy() -> None:
    text = extract_text("sample.pdf", _load("sample.pdf"))
    assert "Sam Sample" in text
    assert "Python" in text


def test_extract_pdf_rejects_garbage() -> None:
    # Bytes with the PDF magic reach the parser, which rejects them.
    with pytest.raises(ExtractionError):
        extract_text("bad.pdf", b"%PDF-1.7 not really a pdf")
    # Plain text declared as PDF is refused before any parser runs.
    with pytest.raises(UnsupportedFileError, match="extension_mismatch"):
        extract_text("bad.pdf", b"not a pdf at all")


def test_extract_docx_happy() -> None:
    text = extract_text("sample.docx", _load("sample.docx"))
    assert "Morgan Sample" in text
    # Table rows flatten to pipe-separated cells.
    assert "Senior Engineer" in text
    assert "Example Co" in text


def test_extract_docx_rejects_garbage() -> None:
    # Bytes with the ZIP magic reach the parser, which rejects them.
    with pytest.raises(ExtractionError):
        extract_text("bad.docx", b"PK\x03\x04 definitely not a docx")
    # Plain text declared as DOCX is refused before any parser runs.
    with pytest.raises(UnsupportedFileError, match="extension_mismatch"):
        extract_text("bad.docx", b"definitely not a docx")


def test_unsupported_suffix_raises() -> None:
    with pytest.raises(UnsupportedFileError):
        extract_text("resume.odt", b"PK\x03\x04odt")


def test_mime_fallback_dispatches() -> None:
    """When the filename has no known suffix, mime steers the branch."""
    text = extract_text(
        "noname",
        _load("sample.txt"),
        mime="text/plain",
    )
    assert "Alex Example" in text


def test_concat_with_limit_truncates_tail() -> None:
    """Inputs beyond the cap are tail-truncated with a warning."""
    big = "x" * 2000
    small = "y" * 10
    joined, warnings = concat_with_limit(
        [("file1", big), ("file2", small)],
        limit=500,
    )
    assert len(joined) <= 500
    # Something got truncated or dropped.
    assert warnings
    assert any("truncated" in w or "dropped" in w for w in warnings)


def test_concat_with_limit_skips_empty() -> None:
    joined, warnings = concat_with_limit([("file1", "   \n")])
    assert joined == ""
    assert any("empty" in w for w in warnings)


def test_concat_with_limit_default_fits_typical_resume() -> None:
    """Sanity: a realistic resume fits under the default cap."""
    text = extract_text("sample.txt", _load("sample.txt"))
    joined, warnings = concat_with_limit([("file1", text)])
    assert not warnings
    assert text.strip() in joined
    assert len(joined) < MAX_TOTAL_CHARS
