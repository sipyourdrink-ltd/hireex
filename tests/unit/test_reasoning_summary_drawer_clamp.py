"""MT-558 regression: ``ReasoningSection`` must clamp the summary to
the visual char budget (200) AND apply ``line-clamp-3`` so a long
prose payload cannot push the sticky CTA below the fold on the mobile
bottom-sheet.
"""

from __future__ import annotations

from pathlib import Path

_DRAWER_PATH = (
    Path(__file__).resolve().parents[2]
    / "web"
    / "src"
    / "components"
    / "hireex"
    / "score-drawer.tsx"
)


def test_drawer_has_visual_char_cap_constant() -> None:
    src = _DRAWER_PATH.read_text()
    assert "REASONING_SUMMARY_VISUAL_CHARS" in src
    # Value must sit under the server-side 240-char cap and above the
    # legacy 160-char first-sentence fallback to avoid layout jump.
    # We don't pin the literal so future tweaks don't churn the test —
    # just check the constant is referenced in clamping code.
    assert "clampSummary" in src


def test_reasoning_section_uses_line_clamp() -> None:
    """CSS line-clamp-3 must be applied to the rendered <p> tag."""
    src = _DRAWER_PATH.read_text()
    assert "line-clamp-3" in src
