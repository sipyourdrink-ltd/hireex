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
import sys

import pytest
from packaging.markers import Marker

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import web_notices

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


def _web_section() -> str:
    text = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    return text.split(web_notices.START, 1)[1].split(web_notices.END, 1)[0]


def test_web_notices_cover_every_production_lockfile_package() -> None:
    section = _web_section()
    parts = re.split(r"^### 4\.[1-4] .*$", section, flags=re.M)
    for part, expected in zip(parts[1:4], web_notices.lock_sets(), strict=True):
        rows = re.findall(r"^\| ([^|]+?) \| ([^|]+?) \| [^|]+ \| [^|]+ \| [^|]+ \|$", part, re.M)
        listed = [f"{n}@{v}" for n, v in rows if n not in ("Package", "---")]
        assert sorted(listed) == expected, (
            "THIRD_PARTY_NOTICES.md section 4 differs from web/pnpm-lock.yaml; "
            "run scripts/third_party_notices.py. "
            f"missing={sorted(set(expected) - set(listed))} "
            f"stale={sorted(set(listed) - set(expected))}"
        )


def test_every_web_package_has_a_licence_text_or_is_named_without_one() -> None:
    section = _web_section()
    rows = re.findall(
        r"^\| ([^|]+?) \| ([^|]+?) \| ([^|]+?) \| [^|]+ \| (JS-\d+|—) \|$", section, re.M
    )
    assert rows
    for name, version, licence, text_id in rows:
        assert licence != "UNKNOWN", name
        if text_id == "—":
            assert f"\n- {name} {version}: {licence}" in section, name
        else:
            assert f"#### Text {text_id}\n" in section, name


def test_images_carry_oci_labels_and_the_notices() -> None:
    for path in ("Dockerfile", "web/Dockerfile"):
        docker = (ROOT / path).read_text(encoding="utf-8")
        for label in (
            'org.opencontainers.image.source="https://github.com/sipyourdrink-ltd/hireex"',
            'org.opencontainers.image.licenses="LicenseRef-Hireex-JSL-1.0"',
            'org.opencontainers.image.version="${HIREEX_VERSION}"',
            'org.opencontainers.image.revision="${HIREEX_BUILD_SHA}"',
        ):
            assert label in docker, (path, label)
        assert "LICENSE NOTICE THIRD_PARTY_NOTICES.md" in docker, path
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "HIREEX_VERSION=${{ github.event.release.tag_name }}" in release


def test_notices_cover_the_operating_system_packages() -> None:
    text = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    section = text.split("## 6. Operating-system packages in the container image", 1)[1]
    for fact in ("/usr/share/doc/", "/usr/share/common-licenses", "snapshot.debian.org"):
        assert fact in section
