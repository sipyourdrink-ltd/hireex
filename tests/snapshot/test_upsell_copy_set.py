"""Copy-drift guard for the approved upsell-anchor scenario keys.

MT-06 shipped the original 12. MT-25 adds 3 keys (match_index, two
post_apply variants) → 15 total, but the ANCHOR_KEYS array tracks the
iteration-stable list at 15 entries while the UPSELL_COPY dict (if
present) can carry the human-readable strings. The count guard here
tracks ANCHOR_KEYS length, which is the authoritative audit surface.

Policy enforced here (from the MT-08 amendment, amended by MT-25):

1. Exactly 12 UPSELL_COPY entries (14 after MT-25, minus the two
   Pro-tasting keys removed with paid-model tasters).
2. Each entry ≤ 120 characters.
3. No exclamation marks (``!``).
4. No imperative leads (``Try …`` / ``Get …`` / ``Buy …`` / etc.).

The check parses the TypeScript source rather than spinning up Node, to
keep the Python suite hermetic.
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_COPY_TS = _REPO_ROOT / "web" / "src" / "lib" / "upsell-copy.ts"

# Match the value side of each entry inside `UPSELL_COPY = { … }`. The
# values are double-quoted string literals on their own line; we accept
# either single-line or wrapped two-line forms (`"a"\n    "b"` is not
# used by the file, but the regex tolerates it).
_VALUE_LINE = re.compile(r"^\s*\"([^\"\\]*(?:\\.[^\"\\]*)*)\"\s*,?\s*$", re.MULTILINE)
_BLOCK = re.compile(
    r"UPSELL_COPY\s*[:=][^=]*?=\s*\{(?P<body>.*?)\}\s*as\s+const",
    re.DOTALL,
)
_ENTRY = re.compile(
    r"\b\w+\s*:\s*\"(?P<value>(?:[^\"\\]|\\.)*)\"",
)

_IMPERATIVE_LEAD = re.compile(
    r"^(Try|Get|Buy|Upgrade|Click|Tap|Sign|Use|Switch|Now|Save|Hurry|Don't)\b",
)


@pytest.fixture(scope="module")
def copy_strings() -> list[str]:
    """Parse ``upsell-copy.ts`` and return the declared UPSELL_COPY values."""
    text = _COPY_TS.read_text(encoding="utf-8")
    block_match = _BLOCK.search(text)
    assert block_match is not None, (
        "Could not locate UPSELL_COPY = { … } block in upsell-copy.ts. "
        "Did the export shape change?"
    )
    block = block_match.group("body")
    return [m.group("value") for m in _ENTRY.finditer(block)]


def test_exactly_twelve_entries(copy_strings: list[str]) -> None:
    """12 keys: MT-25 added two, the Pro-tasting pair was removed."""
    assert len(copy_strings) == 12, copy_strings


def test_each_string_under_120_chars(copy_strings: list[str]) -> None:
    """Every approved string must fit a one-line tooltip without wrapping."""
    for s in copy_strings:
        assert len(s) <= 120, (s, len(s))


def test_no_exclamation_marks(copy_strings: list[str]) -> None:
    """Future-positive scenario rule: no ``!`` anywhere."""
    for s in copy_strings:
        assert "!" not in s, s


def test_no_imperative_leads(copy_strings: list[str]) -> None:
    """Lines must not start with an imperative verb."""
    for s in copy_strings:
        assert not _IMPERATIVE_LEAD.match(s.lstrip()), s


def test_no_obvious_fomo_phrases(copy_strings: list[str]) -> None:
    """Sanity check: no "AI is taking your job" / "last chance" tone."""
    forbidden = (
        "AI is taking",
        "last chance",
        "limited time",
        "act now",
        "while supplies last",
    )
    for s in copy_strings:
        lowered = s.lower()
        for needle in forbidden:
            assert needle.lower() not in lowered, s
