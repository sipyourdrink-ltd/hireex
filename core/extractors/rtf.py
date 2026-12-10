"""Best-effort RTF text extraction (MT-06).

RTF is rare for résumés but the drop-zone advertises plain-text formats
broadly, so we accept ``.rtf`` and extract by stripping the control
words rather than pulling in a heavy dependency. The stripper is a
pragmatic fallback — if the file's text payload is plain ASCII inside
the RTF wrapper (the common case for résumés exported from Word), we
recover it; rich tables / images are dropped silently.

The implementation deliberately avoids ``striprtf`` so we keep the
dependency surface flat. Anything we cannot decode falls back to the
raw text path, which is byte-safe for any input.
"""

from __future__ import annotations

import re

# RTF control words: ``\word`` or ``\word123`` followed by an optional
# space. The space is part of the control sequence and is consumed.
_CONTROL_WORD = re.compile(r"\\[a-zA-Z]+-?\d* ?")
# RTF control symbols: ``\\``, ``\{``, ``\}`` etc — keep the literal char.
_CONTROL_SYMBOL = re.compile(r"\\([\\{}'~_-])")
# Hex-escaped bytes: ``\'XX`` (one byte each). We keep the byte and let
# the latin-1 fallback below handle it.
_HEX_ESCAPE = re.compile(r"\\'([0-9a-fA-F]{2})")
# Group delimiters and the trailing newline RTF sometimes inserts.
_GROUP = re.compile(r"[{}]")


def extract_rtf(data: bytes) -> str:
    """Strip RTF control words and return the embedded plain text.

    Args:
        data: Raw RTF file bytes.

    Returns:
        Best-effort plain-text extraction. Empty string if nothing
        intelligible survived.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1", errors="replace")

    # Replace hex escapes (``\'e9`` for é) with the corresponding byte
    # interpreted as latin-1, which is what most résumé exports use.
    def _hex_sub(match: re.Match[str]) -> str:
        try:
            return bytes([int(match.group(1), 16)]).decode("latin-1")
        except ValueError:
            return ""

    text = _HEX_ESCAPE.sub(_hex_sub, text)
    text = _CONTROL_WORD.sub("", text)
    text = _CONTROL_SYMBOL.sub(r"\1", text)
    text = _GROUP.sub("", text)
    # Collapse runs of whitespace introduced by the strip step.
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
