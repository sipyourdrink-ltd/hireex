"""MT-958: structure invariants for ``/admin/docs/operator-guide`` (EN + RU).

Guards two properties that turn the page from a "wall of text" into a
scannable runbook:

* required H2 sections are present in canonical order in both languages;
* backticked ``path/to/file.ext`` cross-references resolve to real files.

The H2 list mirrors the spec at
``dev/tickets/open/2026-05-01-mt-958-operator-guide-refresh.yaml``.
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest

pytestmark = pytest.mark.skip(
    reason="not-available-in-this-version: the operator guide is not available in this version",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DOC_EN = REPO_ROOT / "docs" / "operator-guide.md"
DOC_RU = REPO_ROOT / "docs" / "ru" / "operator-guide.md"

REQUIRED_EN: tuple[str, ...] = (
    "What brings money",
    "What costs money",
    "What runs when",
    "Where things are configured",
    "When something breaks",
    "Architecture overview",
    "Where to find keys",
)
REQUIRED_RU: tuple[str, ...] = (
    "Что приносит деньги",
    "Что съедает деньги",
    "Что когда бегает",
    "Где что настраивается",
    "Когда что-то ломается",
    "Архитектурный обзор",
    "Где найти ключи",
)
MAX_LINES_PER_LANG: int = 350

_PATH_RE = re.compile(
    r"`([A-Za-z0-9_./\-]+\.(?:py|md|tsx|ts|json|yaml|sql))`",
)


def _h2(text: str) -> list[str]:
    """Return ``## …`` headings in document order."""
    return [m.group(1).strip() for m in re.finditer(r"^## (.+)$", text, re.M)]


def _paths(text: str) -> set[str]:
    """Backticked ``a/b.ext`` references; trims ``:line`` suffixes."""
    out: set[str] = set()
    for m in _PATH_RE.finditer(text):
        cand = m.group(1)
        if "/" not in cand:
            continue
        out.add(cand.split(":", 1)[0])
    return out


@pytest.mark.parametrize(
    ("doc", "required"),
    [(DOC_EN, REQUIRED_EN), (DOC_RU, REQUIRED_RU)],
    ids=["en", "ru"],
)
def test_required_h2_present_in_order(
    doc: Path, required: tuple[str, ...],
) -> None:
    """Every required H2 appears at least once in canonical order."""
    headings = _h2(doc.read_text(encoding="utf-8"))
    missing = [h for h in required if h not in headings]
    assert not missing, f"{doc.name} missing H2(s): {missing!r}"
    indices = [headings.index(h) for h in required]
    assert indices == sorted(indices), (
        f"{doc.name} required H2s out of order: "
        f"{[headings[i] for i in sorted(indices)]!r}"
    )


@pytest.mark.parametrize(
    "doc", [DOC_EN, DOC_RU], ids=["en", "ru"],
)
def test_h2_count_meets_minimum(doc: Path) -> None:
    """At least seven H2 sections — keeps the page scannable."""
    assert len(_h2(doc.read_text(encoding="utf-8"))) >= len(REQUIRED_EN)


@pytest.mark.parametrize(
    "doc", [DOC_EN, DOC_RU], ids=["en", "ru"],
)
def test_doc_size_within_cap(doc: Path) -> None:
    """Each language stays under the spec's 350-line cap."""
    n = len(doc.read_text(encoding="utf-8").splitlines())
    assert n <= MAX_LINES_PER_LANG, f"{doc.name} {n} lines > {MAX_LINES_PER_LANG}"


@pytest.mark.parametrize(
    "doc", [DOC_EN, DOC_RU], ids=["en", "ru"],
)
def test_backtick_paths_resolve(doc: Path) -> None:
    """Every backticked ``a/b.ext`` reference points at a real file."""
    missing: list[str] = []
    for rel in sorted(_paths(doc.read_text(encoding="utf-8"))):
        if "*" in rel or rel.startswith("docs/ru/"):
            continue  # globs / RU translation siblings — not pinned
        # Bare sidebar slugs (``index.md``, ``getting-started.md``) live
        # under ``docs/``; bare references resolve there. References that
        # already start with a directory segment resolve from REPO_ROOT.
        candidates = (REPO_ROOT / rel, REPO_ROOT / "docs" / rel)
        if not any(c.exists() for c in candidates):
            missing.append(rel)
    assert not missing, f"{doc.name} dangling refs: {missing!r}"


def test_en_ru_section_count_matches() -> None:
    """EN and RU share section count — translations mirror EN structure."""
    en = _h2(DOC_EN.read_text(encoding="utf-8"))
    ru = _h2(DOC_RU.read_text(encoding="utf-8"))
    assert len(en) == len(ru), f"H2 drift: EN={len(en)} RU={len(ru)}"
