"""Shared HTML-stripping helper (MT-544).

Single canonical implementation used by every JD parser so the
``role_description`` column carries plaintext only. Stops three classes
of bug at the data-layer boundary:

1. Stored XSS — a Greenhouse / Lever board owner cannot smuggle a
   ``<script>`` tag downstream into the score-drawer or any future
   "view full JD" surface.
2. Prompt injection — HTML comments (``<!-- ... -->``) are dropped
   by BeautifulSoup ``get_text``, so the LLM scorer cannot be coerced
   by hidden directives.
3. Token waste — every ``<p>``/``<div>``/``<strong>`` paid for as
   OpenRouter input is gone. ~30% reduction on a typical 6-12 KB JD.

Idempotent: calling it on already-plaintext input returns the same
string with surrounding whitespace collapsed.
"""

from __future__ import annotations

from bs4 import BeautifulSoup


def strip_html(value: str | None) -> str:
    """Return the plaintext form of an HTML fragment.

    Args:
        value: HTML string, or ``None``/empty for a no-op.

    Returns:
        Plaintext with tags removed, whitespace collapsed via
        ``BeautifulSoup.get_text(" ", strip=True)``. ``<script>`` /
        ``<style>`` content is dropped (bs4 keeps the tag's children
        as text by default — we explicitly extract those tags first to
        match the symmetric posture of the ATS parsers).
    """
    if not value:
        return ""
    soup = BeautifulSoup(value, "lxml")
    # Drop script / style content entirely so the strings inside don't
    # bleed into the output (e.g. inline JS in a Greenhouse rich-text
    # post becomes plaintext otherwise).
    for tag in soup(("script", "style")):
        tag.decompose()
    return soup.get_text(" ", strip=True)
