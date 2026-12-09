"""Markdown extraction: decode + strip YAML front-matter.

We do NOT render markdown — the LLM handles the raw syntax fine and
stripping to plain text would drop useful cues (headings, list
indentation). Front-matter gets dropped because it is usually a
metadata block (title/date/tags) that only adds prompt noise.
"""

from __future__ import annotations

import re

from core.extractors.txt import extract_txt

# Match an opening ``---`` on line 1 and the next ``---`` delimiter on a
# line of its own. DOTALL so the body can span multiple lines.
_FRONT_MATTER = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.DOTALL)


def extract_md(data: bytes) -> str:
    """Decode ``data`` as Markdown and strip YAML front-matter if present."""
    text = extract_txt(data)
    return _FRONT_MATTER.sub("", text, count=1).strip()
