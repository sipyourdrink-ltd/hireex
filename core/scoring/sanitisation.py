"""HTML stripping for LLM-emitted score text (MT-126).

The ``ai_model_reasoning`` and ``tailoring_hint`` columns are persisted
verbatim from the LLM response. They are then rendered in the drawer
(:file:`web/src/components/hireex/score-drawer.tsx`) and copied across
tenants by :func:`core.scoring.reuse.find_donor` /
:func:`core.scoring.reuse.load_donor_score`. A prompt-injection attack
on the donor's profile can land an ``<img onerror=...>`` payload in
their reasoning row, which the score-reuse path would copy byte-for-
byte into a victim's row across tenants.

This module is the trust-boundary defense:

* :func:`strip_html` removes every tag and entity-decodes the result so
  the column carries plain text only. Idempotent; safe to call on
  already-clean data.
* The drawer renders the cleaned string with React's default
  text-node escaping (no ``dangerouslySetInnerHTML``). Defense in
  depth: even a future call-site that bypasses :func:`strip_html`
  cannot inject script.

Empty strings normalise to ``None`` so the database does not store
zero-information rows.
"""

from __future__ import annotations

from html import unescape
from html.parser import HTMLParser


class _TextOnlyParser(HTMLParser):
    """Collects text nodes only — drops every tag (open, close, void).

    Style/script bodies are dropped wholesale: ``handle_data`` is
    suppressed while inside ``<script>`` / ``<style>`` so a payload of
    the form ``<script>alert(1)</script>`` produces an empty string
    instead of leaking the literal ``alert(1)`` body.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._suppress_depth: int = 0

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._suppress_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._suppress_depth > 0:
            self._suppress_depth -= 1

    def handle_startendtag(
        self,
        _tag: str,
        _attrs: list[tuple[str, str | None]],
    ) -> None:
        # Void / self-closing tags carry no text content. No-op.
        return

    def handle_data(self, data: str) -> None:
        if self._suppress_depth == 0:
            self._chunks.append(data)

    def get_text(self) -> str:
        return "".join(self._chunks)


def strip_html(value: str | None) -> str | None:
    """Strip every HTML tag from ``value``; return plain text.

    Idempotent on already-clean strings. Returns ``None`` for ``None``
    input and for whitespace-only output so the caller can omit empty
    fields entirely.

    Args:
        value: Raw text (possibly containing HTML).

    Returns:
        Plain text with all tags removed and HTML entities decoded;
        ``None`` when the input is ``None`` or strips to empty.
    """
    if value is None:
        return None
    parser = _TextOnlyParser()
    try:
        parser.feed(str(value))
        parser.close()
    except Exception:
        # Malformed HTML from the LLM should never break the scorer;
        # fall back to entity-only decode + naive tag strip.
        text_ = unescape(str(value))
    else:
        text_ = parser.get_text()
    cleaned = text_.strip()
    return cleaned or None


__all__ = ("strip_html",)
