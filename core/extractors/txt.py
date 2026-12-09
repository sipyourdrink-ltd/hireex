"""Plain-text extraction with a BOM-first encoding waterfall (MT-533).

Cyrillic / Hebrew / Arabic résumés exported from Notepad-class editors
land here as cp1251 or UTF-16-LE/BE — the previous "UTF-8 → latin-1
with replace" fallback silently produced mojibake (every Cyrillic
glyph became two latin-1 code points). The auto-profile LLM is
forgiving enough to extract a JSON envelope from gibberish, so the
user landed on /triage with an empty profile and zero scoring signal.

Strategy:

1. Detect a UTF-8 / UTF-16-LE / UTF-16-BE BOM and decode strictly.
2. Try a small ordered cascade of likely encodings: UTF-8, cp1251,
   cp1252, UTF-16-LE, UTF-16-BE, latin-1 (last resort).
3. The first encoding that decodes without error AND yields a string
   whose replacement-character ratio is below a threshold wins.
4. If none qualifies, raise ``ExtractionError("encoding_unrecognised")``
   so the API surfaces the structured 422 (kind=``extract_unsupported``
   per MT-531 routing) and the SPA mounts the paste-text recovery.
"""

from __future__ import annotations

import codecs

from core.extractors.errors import ExtractionError

# Decoder cascade in order of preference. UTF-8 stays first because
# it covers ~99% of real-world résumés; the cp125x pair handles
# Notepad-class Windows exports (Russian, Western European); UTF-16
# variants land BOM-less Windows-internal saves; latin-1 is the
# byte-safe last resort that we still treat as "good enough" only
# when no replacement chars survive.
_DECODER_CASCADE: tuple[str, ...] = (
    "utf-8",
    "cp1251",
    "cp1252",
    "utf-16-le",
    "utf-16-be",
    "latin-1",
)

# Replacement-char threshold: any decode that produces > 0.5 % U+FFFD
# is treated as failed (likely a wrong encoding survived strict mode
# by accident). Real résumés have effectively zero replacement chars.
_REPLACEMENT_RATIO_LIMIT: float = 0.005


def _decode_with_bom(data: bytes) -> str | None:
    """Return the decoded body when ``data`` carries a recognised BOM.

    UTF-8 / UTF-16-LE / UTF-16-BE only — UTF-32 BOMs are vanishingly
    rare on résumés and would be picked up by the cascade anyway.
    """
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8) :].decode("utf-8")
    if data.startswith(codecs.BOM_UTF16_LE):
        return data[len(codecs.BOM_UTF16_LE) :].decode("utf-16-le")
    if data.startswith(codecs.BOM_UTF16_BE):
        return data[len(codecs.BOM_UTF16_BE) :].decode("utf-16-be")
    return None


def _replacement_ratio(text: str) -> float:
    """Return the share of U+FFFD glyphs in ``text``.

    Used to reject wrong-encoding decodes that survive ``strict`` mode
    purely by coincidence (e.g. cp1252 over a UTF-8 byte stream).
    """
    if not text:
        return 0.0
    return text.count("�") / len(text)


def extract_txt(data: bytes) -> str:
    """Decode ``data`` as text, choosing the best encoding from a cascade.

    Args:
        data: The raw file bytes.

    Returns:
        The decoded, stripped text.

    Raises:
        ExtractionError: ``encoding_unrecognised`` when no encoding in
            the cascade decodes the bytes without producing a body
            dominated by replacement characters.
    """
    if not data:
        return ""

    # Fast path: a BOM removes all ambiguity.
    bom_decoded = _decode_with_bom(data)
    if bom_decoded is not None:
        return bom_decoded.strip()

    # Strict cascade — keep the first decode that produces a clean body.
    for encoding in _DECODER_CASCADE:
        try:
            decoded = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if _replacement_ratio(decoded) <= _REPLACEMENT_RATIO_LIMIT:
            return decoded.strip()

    # Final attempt: latin-1 with ``replace``. If that also tips over the
    # ratio guard, the file is genuinely undecodable as text — surface
    # the structured error so the SPA can route to paste-text recovery
    # rather than feeding gibberish to the LLM.
    fallback = data.decode("latin-1", errors="replace")
    if _replacement_ratio(fallback) <= _REPLACEMENT_RATIO_LIMIT:
        return fallback.strip()
    raise ExtractionError("encoding_unrecognised")
