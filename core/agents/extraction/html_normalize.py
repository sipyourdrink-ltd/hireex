"""HTML normalization before heuristic / LLM extraction (A-11).

Deterministic, synchronous, zero-dependency. Strips noise (``<script>``,
``<style>``, ``<nav>``, ``<noscript>``, ``<template>``, HTML comments),
collapses whitespace, decodes entities, and truncates to ``max_chars``.

Used by Path D (``ExtractCustomHtmlProbe``) before the cache-key hash is
computed so "same logical page modulo boilerplate" deduplicates against
the same probe row. Also used by Path C as a cheap pre-filter on the
heuristic input stream.
"""

from __future__ import annotations

import html as _html
import re

_STRIP_TAGS: tuple[str, ...] = (
    "script",
    "style",
    "nav",
    "noscript",
    "template",
    "svg",
    "iframe",
)

# Match paired tags *and* their contents — case-insensitive, multiline,
# DOTALL so newlines inside a <script> body are consumed. Built once per
# tag at import time so the compiled patterns live across calls.
_TAG_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(
        rf"<{tag}\b[^>]*>.*?</{tag}\s*>",
        flags=re.IGNORECASE | re.DOTALL,
    )
    for tag in _STRIP_TAGS
)
# Self-closing / unterminated variants of the same tags (``<script/>`` or
# a stray ``<script src="...">`` with no closing tag later on the page).
_SELF_CLOSING_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(rf"<{tag}\b[^>]*/?>", flags=re.IGNORECASE) for tag in _STRIP_TAGS
)
_COMMENT = re.compile(r"<!--.*?-->", flags=re.DOTALL)
_ANY_TAG = re.compile(r"<[^>]+>")
_WHITESPACE = re.compile(r"\s+")


def normalize(html: str, *, max_chars: int = 30_000) -> str:
    """Return a noise-stripped, entity-decoded, truncated view of ``html``.

    Args:
        html: Raw HTML body (any encoding already decoded to ``str``).
        max_chars: Hard cap on the returned string length. Defaults to
            30_000 to stay inside the cheapest LLM tier's context window
            with room left for the prompt. Truncation is a plain
            ``[:max_chars]`` — no smart trimming.

    Returns:
        Normalized text view. Empty string on empty / whitespace-only
        input. Never raises; degenerate HTML is dropped silently.
    """
    if not html:
        return ""
    stripped = _COMMENT.sub(" ", html)
    for pattern in _TAG_PATTERNS:
        stripped = pattern.sub(" ", stripped)
    for pattern in _SELF_CLOSING_PATTERNS:
        stripped = pattern.sub(" ", stripped)
    # Replace remaining tags with a space so adjacent words don't glue
    # together after whitespace collapse.
    stripped = _ANY_TAG.sub(" ", stripped)
    stripped = _html.unescape(stripped)
    collapsed = _WHITESPACE.sub(" ", stripped).strip()
    if len(collapsed) > max_chars:
        return collapsed[:max_chars]
    return collapsed


__all__ = ("normalize",)
