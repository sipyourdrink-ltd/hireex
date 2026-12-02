"""MT-555 regression: ``isDealbreaker`` must key on the persisted
enum, not a derived score threshold. The legacy ``row.score <= 0``
heuristic was dead code because every score axis is clamped to
``[1, 99]`` server-side. We pin the predicate via static-analysis on
the TSX source so a future refactor cannot quietly regress.
"""

from __future__ import annotations

from pathlib import Path
import re

_DRAWER_PATH = (
    Path(__file__).resolve().parents[2]
    / "web"
    / "src"
    / "components"
    / "hireex"
    / "score-drawer.tsx"
)


def test_dealbreaker_predicate_uses_enum_not_score() -> None:
    src = _DRAWER_PATH.read_text()
    pattern = re.compile(
        r"function isDealbreaker\(row: ScoreDrawerRow\)[^}]+}",
        re.DOTALL,
    )
    match = pattern.search(src)
    assert match is not None, "isDealbreaker function not found"
    body = match.group(0)
    assert "dealbreakerReason" in body, (
        "isDealbreaker must read row.dealbreakerReason, not row.score "
        "(see MT-555: integer axes clamp at [1,99] server-side, so "
        "score <= 0 is unreachable)."
    )
    assert "row.score <= 0" not in body, (
        "Dead-code heuristic still in place — MT-555 fix regressed."
    )
