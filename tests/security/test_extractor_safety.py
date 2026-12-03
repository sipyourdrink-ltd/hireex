"""MT-189 — magic-byte sniff + zip-bomb guard for the upload extractor."""

from __future__ import annotations

import io
import zipfile

import pytest

from core.extractors import ExtractionError, UnsupportedFileError, extract_text
from core.extractors.dispatcher import _check_zip_bomb, _sniff_kind


class TestSniffKind:
    """``_sniff_kind`` maps the first bytes to a canonical suffix."""

    def test_pdf_magic(self) -> None:
        assert _sniff_kind(b"%PDF-1.5\n") == ".pdf"

    def test_docx_zip_magic(self) -> None:
        assert _sniff_kind(b"PK\x03\x04xx") == ".docx"

    def test_rtf_magic(self) -> None:
        assert _sniff_kind(b"{\\rtf1\\...") == ".rtf"

    def test_text_falls_through(self) -> None:
        assert _sniff_kind(b"hello world\n") == ".txt"

    def test_empty_returns_none(self) -> None:
        assert _sniff_kind(b"") is None

    def test_binary_garbage_returns_none(self) -> None:
        # Not UTF-8 and not cp1252 (0x81, 0x8d, 0x8f, 0x90, 0x9d are
        # undefined there). A leading FF FE would be a UTF-16 BOM, which
        # MT-533 deliberately routes to the text extractor.
        assert _sniff_kind(b"\x81\x8d\x8f\x90\x9d\x00") is None

    def test_utf16_bom_routes_to_text(self) -> None:
        assert _sniff_kind(b"\xff\xfe\x00\x01\x02") == ".txt"


class TestExtensionMismatch:
    """A declared suffix that disagrees with the sniffed bytes is rejected."""

    def test_pdf_filename_with_docx_bytes_rejected(self) -> None:
        # ZIP magic claims DOCX but filename declares PDF -> 415.
        zip_bytes = b"PK\x03\x04" + b"\x00" * 30
        with pytest.raises(UnsupportedFileError, match="extension_mismatch"):
            extract_text("resume.pdf", zip_bytes, mime="application/pdf")

    def test_pdf_bytes_in_docx_filename_rejected(self) -> None:
        with pytest.raises(UnsupportedFileError, match="extension_mismatch"):
            extract_text("resume.docx", b"%PDF-1.5\nbody")

    def test_md_and_txt_aliased(self) -> None:
        # Plain text is interchangeable between .md and .txt — no mismatch.
        result = extract_text("notes.md", b"hello world", mime="text/plain")
        assert "hello" in result.lower()


class TestZipBombGuard:
    """``_check_zip_bomb`` refuses bombastic ZIP archives."""

    def test_passes_for_normal_docx(self) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", "<?xml ?>")
            zf.writestr("word/document.xml", "<w:document>hello</w:document>")
        # No raise.
        _check_zip_bomb(buf.getvalue())

    def test_rejects_huge_uncompressed_total(self) -> None:
        # Build a zip whose deflated body is small but uncompressed >30 MiB.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            # 50 MB of repeating bytes — high compression ratio.
            zf.writestr("payload.xml", "A" * (50 * 1024 * 1024))
        with pytest.raises(ExtractionError, match="decompression_bomb_blocked"):
            _check_zip_bomb(buf.getvalue())

    def test_rejects_extreme_ratio(self) -> None:
        # 10 MB single member compressed to a few KB → trips the ratio gate.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            zf.writestr("doc.xml", "B" * (10 * 1024 * 1024))
        with pytest.raises(ExtractionError, match="decompression_bomb_blocked"):
            _check_zip_bomb(buf.getvalue())

    def test_rejects_bad_zip(self) -> None:
        with pytest.raises(ExtractionError):
            _check_zip_bomb(b"PK\x03\x04not a real zip")
