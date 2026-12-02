"""Filename/mime-aware dispatcher + concat helper for resume uploads.

:func:`extract_text` chooses the right per-format extractor by *sniffed*
content-type first, with filename suffix and mime hint as fallbacks
(MT-189). :func:`concat_with_limit` glues multiple extracted strings
together under a single hard character cap so the LLM prompt stays
bounded regardless of how many files the user drops.

MT-189 — three layers of upload safety:

1. **Magic-byte sniff** — every dispatch starts by looking at the first
   8 bytes of the upload. ``%PDF-`` → ``.pdf``, ``PK\\x03\\x04`` → ZIP
   (``.docx``), ``{\\rtf`` → ``.rtf``, UTF-8 text → ``.md``/``.txt``.
   If the sniffed kind disagrees with the declared suffix, the
   dispatcher raises :class:`UnsupportedFileError` so an attacker cannot
   smuggle a DOCX through ``filename=resume.pdf`` to hit a different
   parser's CVE surface.
2. **Decompression-bomb guard** — DOCX is a ZIP archive. Before handing
   the bytes to ``python-docx`` we walk ``infolist()`` and refuse the
   file when the cumulative uncompressed size exceeds 30 MiB or when
   any member's compression ratio exceeds 100×. The standard library's
   ``zipfile.ZipFile`` does not enforce this on its own (CVE-2007-4559
   class).
3. **Caller-side parse timeout** — extractor calls remain synchronous,
   but the API routes wrap ``extract_text`` in ``asyncio.wait_for`` so a
   pypdf hot-loop CVE cannot pin a request thread for tens of seconds.
"""

from __future__ import annotations

import io
import logging
import zipfile

from core.extractors.docx import extract_docx
from core.extractors.errors import ExtractionError, UnsupportedFileError
from core.extractors.md import extract_md
from core.extractors.pdf import extract_pdf
from core.extractors.rtf import extract_rtf
from core.extractors.txt import extract_txt

log = logging.getLogger(__name__)

# Ceiling on the concatenated prompt payload (chars, not tokens). At a
# typical 3-4 chars/token this leaves ~15 K tokens for the resume + ~1 K
# for the instruction envelope, well under every free-tier context
# window we target. Tail beyond the cap is dropped with a warning.
MAX_TOTAL_CHARS: int = 60_000

# All suffixes we claim to handle. The upload endpoint echoes this into
# its error copy on reject paths so the UI never has to hardcode it.
SUPPORTED_SUFFIXES: tuple[str, ...] = (".pdf", ".docx", ".md", ".txt", ".rtf")

_MIME_TO_SUFFIX: dict[str, str] = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "text/markdown": ".md",
    "text/x-markdown": ".md",
    "text/plain": ".txt",
    "application/rtf": ".rtf",
    "text/rtf": ".rtf",
}

_DISPATCH = {
    ".pdf": extract_pdf,
    ".docx": extract_docx,
    ".md": extract_md,
    ".txt": extract_txt,
    ".rtf": extract_rtf,
}

# MT-189 — decompression-bomb guards for the DOCX path.
_DOCX_MAX_UNCOMPRESSED_BYTES: int = 30 * 1024 * 1024
_DOCX_MAX_RATIO: int = 100


def _sniff_kind(data: bytes) -> str | None:
    """Return the canonical suffix sniffed from ``data``'s first bytes.

    The sniff covers every supported upload format. Callers compare
    the result against the declared suffix; mismatch means the upload
    lied about its type and the dispatcher refuses to hand the bytes
    to the wrong parser.

    MT-533: a UTF-8 / UTF-16-LE / UTF-16-BE BOM is a strong text
    indicator. A BOM-bearing file failed the cheap UTF-8 probe (the
    UTF-16 sentinels look like binary), so the dispatcher used to fall
    through to ``UnsupportedFileError`` instead of routing to
    :func:`core.extractors.txt.extract_txt`'s encoding cascade.

    MT-537: scan the first 1 KB for ``%PDF-`` rather than only the
    first 8 bytes. Apple Pages, MS Word "Save as PDF", and older
    LaTeX toolchains can ship a few stray bytes (``\\xef\\xbb\\xbf``
    UTF-8 BOM, ``<?xml`` preamble) before the magic, so the strict
    head check produced false-positive ``extension_mismatch`` 415s
    on legitimate résumés.
    """
    if not data:
        return None
    head = data[:8]
    # PK / RTF magic stay anchored at byte 0 — the spec mandates it.
    if head.startswith(b"PK\x03\x04"):
        return ".docx"
    if head.startswith(b"{\\rtf"):
        return ".rtf"
    if head.startswith(b"%PDF-"):
        return ".pdf"
    # MT-537: PDF magic may sit a handful of bytes in. Scan the first
    # 1 KB so BOM / XML / EOL stragglers do not invalidate the sniff.
    window = data[:1024]
    if b"%PDF-" in window:
        return ".pdf"
    # MT-533: treat any UTF-8 / UTF-16 BOM as plain text — the txt
    # extractor handles the encoding waterfall.
    if (
        head.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
        or head.startswith(b"\xff\xfe")  # UTF-16-LE BOM
        or head.startswith(b"\xfe\xff")  # UTF-16-BE BOM
    ):
        return ".txt"
    # Plain text — a quick UTF-8 / ASCII probe on the 1 KB window.
    try:
        window.decode("utf-8")
    except UnicodeDecodeError:
        # Fall back to a tolerant probe: cp1252 decodes any byte stream,
        # but real text produces zero replacement chars. Treat a clean
        # cp1252 decode as a "probably .txt" signal so cp1251 / cp1252
        # exports route through the txt extractor's encoding cascade.
        try:
            window.decode("cp1252")
        except UnicodeDecodeError:
            return None
        return ".txt"
    return ".txt"


def _check_zip_bomb(data: bytes) -> None:
    """Reject a DOCX whose uncompressed footprint or ratio is bombastic.

    Raises:
        ExtractionError: cumulative uncompressed size > 30 MiB or any
            member has compress ratio > 100×. The error class is
            mapped to a 413 ``decompression_bomb_blocked`` upstream.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            total = 0
            for info in zf.infolist():
                total += info.file_size
                if total > _DOCX_MAX_UNCOMPRESSED_BYTES:
                    raise ExtractionError(
                        "decompression_bomb_blocked: "
                        f"uncompressed {total} > {_DOCX_MAX_UNCOMPRESSED_BYTES}",
                    )
                ratio = info.file_size / max(info.compress_size, 1)
                if ratio > _DOCX_MAX_RATIO:
                    raise ExtractionError(
                        "decompression_bomb_blocked: "
                        f"member {info.filename!r} ratio={ratio:.1f}× exceeds {_DOCX_MAX_RATIO}",
                    )
    except zipfile.BadZipFile as exc:
        raise ExtractionError(f"docx_bad_zip: {exc}") from exc


def _resolve_suffix(filename: str, mime: str | None) -> str:
    """Return the canonical dispatch suffix for ``(filename, mime)``."""
    lower = filename.lower()
    for suffix in SUPPORTED_SUFFIXES:
        if lower.endswith(suffix):
            return suffix
    if mime and mime in _MIME_TO_SUFFIX:
        return _MIME_TO_SUFFIX[mime]
    raise UnsupportedFileError(
        f"unsupported file: name={filename!r} mime={mime!r}; "
        f"accepted suffixes: {', '.join(SUPPORTED_SUFFIXES)}",
    )


def extract_text(
    filename: str,
    data: bytes,
    *,
    mime: str | None = None,
) -> str:
    """Dispatch on sniffed kind / suffix / mime and return extracted text.

    MT-189: the sniffed magic bytes win over both the filename suffix
    and the Content-Type hint. A mismatch (declared suffix says PDF,
    bytes say DOCX) raises :class:`UnsupportedFileError` with kind
    ``extension_mismatch`` so an attacker cannot smuggle a malformed
    payload through the wrong parser. DOCX uploads pass an additional
    decompression-bomb check before ``python-docx`` ever opens them.

    Args:
        filename: Source filename (used for suffix dispatch). Case
            insensitive.
        data: Raw file bytes.
        mime: Optional Content-Type hint from the multipart upload.

    Returns:
        Extracted plain text.

    Raises:
        UnsupportedFileError: suffix + mime combination is not handled,
            or the sniffed kind disagrees with the declared suffix.
        ExtractionError: the file could not be parsed, or a DOCX
            decompression bomb was detected.
    """
    suffix = _resolve_suffix(filename, mime)
    sniffed = _sniff_kind(data)
    if sniffed is not None and sniffed != suffix:
        # ``.txt`` and ``.md`` are interchangeable — both are plain text
        # and the parsers behave identically on the bytes.
        text_aliases = {".txt", ".md"}
        if not (sniffed in text_aliases and suffix in text_aliases):
            raise UnsupportedFileError(
                f"extension_mismatch: declared={suffix!r} sniffed={sniffed!r} "
                f"name={filename!r}",
            )
    elif sniffed is None and suffix in {".pdf", ".docx", ".rtf"}:
        # MT-537: the sniff could not confidently identify the bytes,
        # but the declared suffix is a binary format whose own library
        # (pypdf / python-docx / striprtf) does its own validation. A
        # false-positive sniff (Apple Pages PDF with leading garbage,
        # LaTeX-pdf with ``<?xml`` preamble, BOM-prefixed PDF) would
        # otherwise raise UnsupportedFileError here and the user has
        # no recovery — the SPA mounted a generic toast and dropped
        # them back to the dropzone. Trust the suffix; the extractor
        # below raises ExtractionError for genuinely-malformed bytes.
        log.warning(
            "extractor.sniff_inconclusive name=%s suffix=%s",
            filename,
            suffix,
        )
    if suffix == ".docx":
        # MT-189: zip-bomb guard before any deflate happens. The check
        # runs in the same thread; cheap enough that latency is dwarfed
        # by the actual python-docx parse.
        _check_zip_bomb(data)
    fn = _DISPATCH.get(suffix)
    if fn is None:
        # Defensive: _resolve_suffix only returns a known suffix, but
        # guard against future additions to SUPPORTED_SUFFIXES forgetting
        # to wire the dispatch table.
        raise UnsupportedFileError(f"no extractor for suffix: {suffix!r}")
    return fn(data)


def concat_with_limit(
    chunks: list[tuple[str, str]],
    *,
    limit: int = MAX_TOTAL_CHARS,
) -> tuple[str, list[str]]:
    """Concatenate ``(label, text)`` chunks under a hard character cap.

    Each chunk is prefixed by a labelled separator so the LLM can tell
    the sources apart without leaking private filenames — the labels
    should be opaque (``file1`` / ``file2`` …), not the original names.

    Args:
        chunks: ordered ``(label, extracted_text)`` tuples. Empty chunks
            are skipped.
        limit: hard character ceiling on the output. Default
            :data:`MAX_TOTAL_CHARS`.

    Returns:
        ``(joined_text, warnings)`` tuple. ``warnings`` is a list of
        user-safe strings describing any truncation.
    """
    pieces: list[str] = []
    total = 0
    warnings: list[str] = []
    for label, text in chunks:
        if not text.strip():
            warnings.append(f"{label}: empty after extraction")
            continue
        header = f"\n\n--- BEGIN {label} ---\n"
        footer = f"\n--- END {label} ---\n"
        room = limit - total - len(header) - len(footer)
        if room <= 0:
            warnings.append(
                f"{label}: dropped entirely — concat limit of {limit} chars reached.",
            )
            log.warning("extractor_concat_drop label=%s limit=%d", label, limit)
            continue
        body = text if len(text) <= room else text[:room]
        if len(body) < len(text):
            dropped = len(text) - len(body)
            warnings.append(
                f"{label}: truncated tail — {dropped} chars dropped "
                f"(concat limit {limit}).",
            )
            log.warning(
                "extractor_concat_truncated label=%s dropped=%d limit=%d",
                label,
                dropped,
                limit,
            )
        pieces.append(f"{header}{body}{footer}")
        total += len(header) + len(body) + len(footer)
    return "".join(pieces).strip(), warnings
