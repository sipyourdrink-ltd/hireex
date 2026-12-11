"""THIRD_PARTY_NOTICES.md section 3.1 must list exactly the Python runtime set the image installs.

The image runs `uv sync --frozen --no-dev` on Linux, CPython 3.12. This test
exports that set from uv.lock (offline) and compares names and versions with
the table, so a dependency change that forgets to rerun
`scripts/third_party_notices.py` fails here instead of shipping stale notices.
"""

from __future__ import annotations

import pathlib
import re
import shutil
import subprocess

import pytest
from packaging.markers import Marker

ROOT = pathlib.Path(__file__).resolve().parents[1]
LINUX_CP312 = {
    "implementation_name": "cpython",
    "platform_python_implementation": "CPython",
    "platform_system": "Linux",
    "sys_platform": "linux",
    "os_name": "posix",
    "platform_machine": "x86_64",
    "python_version": "3.12",
    "python_full_version": "3.12.0",
    "implementation_version": "3.12.0",
    "platform_release": "",
    "platform_version": "",
    "extra": "",
}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _locked_runtime() -> dict[str, str]:
    out = subprocess.run(
        ["uv", "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-project", "--no-header"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    found = {}
    for line in out.splitlines():
        line = line.strip()
        if not line or line[0] in "#-":
            continue
        spec, _, marker = line.partition(";")
        if marker.strip() and not Marker(marker.strip()).evaluate(LINUX_CP312):
            continue
        name, _, version = spec.partition("==")
        found[_norm(name.split("[")[0])] = version.strip()
    return found


def _listed_runtime() -> dict[str, str]:
    text = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    section = text.split("### 3.1 ", 1)[1].split("### 3.2 ", 1)[0]
    rows = re.findall(r"^\| ([^|]+?) \| ([^|]+?) \| [^|]+ \| [^|]+ \| [^|]+ \|$", section, re.M)
    return {_norm(n): v for n, v in rows if n not in ("Package", "---")}


@pytest.mark.skipif(
    shutil.which("uv") is None, reason="uv is needed to export the locked runtime set"
)
def test_runtime_notices_match_the_lockfile() -> None:
    locked, listed = _locked_runtime(), _listed_runtime()
    versions = {
        k: (listed[k], locked[k]) for k in set(listed) & set(locked) if listed[k] != locked[k]
    }
    assert listed == locked, (
        "THIRD_PARTY_NOTICES.md section 3.1 differs from uv.lock; "
        "run scripts/third_party_notices.py. "
        f"missing={sorted(set(locked) - set(listed))} stale={sorted(set(listed) - set(locked))} "
        f"versions={versions}"
    )


def test_runtime_count_heading_matches_rows() -> None:
    text = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    count = int(
        re.search(
            r"^### 3\.1 Runtime packages installed in the image \((\d+)\)$", text, re.M
        ).group(1)
    )
    assert count == len(_listed_runtime())
