"""Release numbering rule: docs/versioning.md and scripts/check_version.py.

Release numbers run 0.1 .. 0.9, 0.91 .. 0.99, 0.991 .. and never reach 1.
These tests pin the sequence, the three written forms, the allowed steps
between releases, and that the project files and the release workflow
follow the rule.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import pytest
from packaging.version import Version

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "check_version.py"


def _load_script() -> ModuleType:
    # ``tests/scripts`` is a package, so ``import scripts`` does not reach the
    # repository's ``scripts/`` directory. Load the file by path instead.
    spec = importlib.util.spec_from_file_location("hireex_check_version", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check_version = _load_script()
Release = check_version.Release
parse = check_version.parse
step_error = check_version.step_error


def _sequence(count: int) -> list[str]:
    minors = ["1"]
    while len(minors) < count:
        minors.append(check_version.next_minor(minors[-1]))
    return minors


# --- The sequence ------------------------------------------------------------


def test_sequence_adds_a_digit_after_every_nine() -> None:
    numbers = [f"0.{minor}" for minor in _sequence(20)]
    assert numbers[:9] == [f"0.{digit}" for digit in range(1, 10)]
    assert numbers[9:18] == [f"0.9{digit}" for digit in range(1, 10)]
    assert numbers[18:20] == ["0.991", "0.992"]


def test_position_counts_releases_from_one() -> None:
    for index, minor in enumerate(_sequence(60), start=1):
        assert Release(minor, 0).position == index


def test_sequence_increases_under_every_ordering_tools_apply() -> None:
    minors = _sequence(60)
    numbers = [f"0.{minor}" for minor in minors]
    technical = [f"{number}.0" for number in numbers]

    def increasing(keys: list) -> bool:
        return all(left < right for left, right in zip(keys, keys[1:], strict=False))

    assert increasing([Decimal(number) for number in numbers])
    assert all(Decimal(number) < 1 for number in numbers)
    assert increasing([Version(value) for value in technical])
    assert increasing(technical)  # plain string order
    assert increasing([Release(minor, 0).sort_key for minor in minors])
    # Semantic Versioning compares the segments as integers.
    assert increasing([int(minor) for minor in minors])


# --- The written forms ---------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "form", "expected"),
    [
        ("0.1.0", "python", Release("1", 0)),
        ("0.91.3", "python", Release("91", 3)),
        ("0.92.0rc1", "python", Release("92", 0, 1)),
        ("0.999.12", "npm", Release("999", 12)),
        ("0.92.0-rc.2", "npm", Release("92", 0, 2)),
        ("v0.9.0", "tag", Release("9", 0)),
        ("v0.991.0-rc.1", "tag", Release("991", 0, 1)),
    ],
)
def test_accepted_forms(text: str, form: str, expected: Release) -> None:
    assert parse(text, form) == expected


@pytest.mark.parametrize(
    ("text", "form"),
    [
        ("1.0.0", "python"),  # the sequence never reaches 1
        ("0.10.0", "python"),  # no zero after the point
        ("0.90.0", "python"),
        ("0.19.0", "python"),  # a digit may follow nines only
        ("0.901.0", "python"),
        ("0.0.0", "python"),
        ("0.91", "python"),  # the patch segment is required
        ("0.91.01", "python"),
        ("0.92.0-rc.1", "python"),  # npm spelling in pyproject.toml
        ("0.92.0rc1", "npm"),  # Python spelling in package.json
        ("0.91.0", "tag"),  # a tag starts with v
        ("v0.91", "tag"),
        ("v0.92.0-rc.0", "tag"),
        ("v0.91.0 ", "tag"),
    ],
)
def test_rejected_forms(text: str, form: str) -> None:
    with pytest.raises(ValueError, match="release numbering rule"):
        parse(text, form)


def test_the_three_forms_name_one_release() -> None:
    assert parse("0.92.0rc1", "python") == parse("0.92.0-rc.1", "npm")
    assert parse("0.92.0-rc.1", "npm") == parse("v0.92.0-rc.1", "tag")
    assert str(parse("v0.91.2", "tag")) == "0.91.2"
    assert parse("v0.91.2", "tag").number == "0.91"


# --- Steps between releases ----------------------------------------------------


@pytest.mark.parametrize(
    ("previous", "new"),
    [
        ("v0.1.0", "v0.2.0"),
        ("v0.9.0", "v0.91.0"),
        ("v0.99.4", "v0.991.0"),
        ("v0.91.0", "v0.91.1"),  # a fix keeps the number
        ("v0.91.0", "v0.92.0-rc.1"),
        ("v0.92.0-rc.1", "v0.92.0-rc.2"),
        ("v0.92.0-rc.2", "v0.92.0"),
        ("v0.91.1", "v0.91.2-rc.1"),
    ],
)
def test_allowed_steps(previous: str, new: str) -> None:
    assert step_error(parse(previous, "tag"), parse(new, "tag")) is None


@pytest.mark.parametrize(
    ("previous", "new", "reason"),
    [
        ("v0.2.0", "v0.2.0", "is not after"),
        ("v0.91.0", "v0.9.0", "is not after"),
        ("v0.92.0", "v0.92.0-rc.1", "is not after"),
        ("v0.9.0", "v0.99.0", "not the next step"),
        ("v0.1.0", "v0.3.0", "not the next step"),
        ("v0.9.0", "v0.91.1", "not the next step"),
        ("v0.91.0", "v0.91.2", "skips a patch"),
    ],
)
def test_refused_steps(previous: str, new: str, reason: str) -> None:
    problem = step_error(parse(previous, "tag"), parse(new, "tag"))
    assert problem is not None and reason in problem


def test_highest_ignores_other_tag_names_and_the_tag_itself() -> None:
    tags = ["v0.9.0", "nightly", "v0.91.0-rc.1", "v0.2.0", "v1.0.0", "v0.91.0"]
    assert check_version.highest(tags, exclude="v0.91.0") == Release("91", 0, 1)
    assert check_version.highest(["nightly"], exclude="v0.1.0") is None


# --- The project itself --------------------------------------------------------


def _project(tmp_path: Path, python: str, npm: str) -> Path:
    (tmp_path / "web").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "example"\nversion = "{python}"\n', encoding="utf-8"
    )
    (tmp_path / "web" / "package.json").write_text(json.dumps({"version": npm}), encoding="utf-8")
    return tmp_path


def test_project_files_follow_the_rule() -> None:
    assert check_version.check(PROJECT_ROOT) == []


def test_check_reports_files_that_disagree(tmp_path: Path) -> None:
    root = _project(tmp_path, "0.91.0", "0.9.0")
    errors = check_version.check(root)
    assert len(errors) == 1 and "different releases" in errors[0]


def test_check_reports_each_malformed_version(tmp_path: Path) -> None:
    root = _project(tmp_path, "1.0.0", "0.10.0")
    errors = check_version.check(root, tag="0.91.0")
    assert [error.split(":")[0] for error in errors] == [
        "pyproject.toml",
        "web/package.json",
        "tag",
    ]


def test_check_compares_the_tag_with_the_files_and_with_existing_tags(tmp_path: Path) -> None:
    root = _project(tmp_path, "0.91.0", "0.91.0")
    assert check_version.check(root, tag="v0.91.0", existing_tags=["v0.9.0", "v0.91.0"]) == []
    assert check_version.check(root, tag="v0.91.0", existing_tags=[]) == []
    mismatch = check_version.check(root, tag="v0.92.0")
    assert len(mismatch) == 1 and "different releases" in mismatch[0]
    skipped = check_version.check(root, tag="v0.91.0", existing_tags=["v0.8.0"])
    assert len(skipped) == 1 and "not the next step" in skipped[0]


def test_command_line_exit_codes(tmp_path: Path) -> None:
    def run(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )

    root = _project(tmp_path, "0.91.0", "0.91.0")
    passed = run("--root", str(root), "--tag", "v0.91.0", "--existing-tags", "-", stdin="v0.9.0\n")
    assert passed.returncode == 0, passed.stderr
    assert "release number 0.91" in passed.stdout

    failed = run("--root", str(root), "--tag", "v0.91.0", "--existing-tags", "-", stdin="v0.99.0\n")
    assert failed.returncode == 1
    assert "is not after" in failed.stderr

    assert run("--root", str(root), "--existing-tags", "-").returncode == 2


def test_release_workflow_checks_the_tag_before_building() -> None:
    workflow = (PROJECT_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    check = workflow.index("scripts/check_version.py")
    assert '--tag "$TAG" --existing-tags -' in workflow
    assert check < workflow.index("docker/build-push-action")


def test_rule_is_documented_in_both_languages() -> None:
    for path in ("docs/versioning.md", "docs/ru/versioning.md"):
        text = (PROJECT_ROOT / path).read_text(encoding="utf-8")
        assert "`0.9` → `0.91`" in text, path
        assert "scripts/check_version.py" in text, path
