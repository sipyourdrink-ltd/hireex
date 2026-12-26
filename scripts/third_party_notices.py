#!/usr/bin/env python3
"""Regenerate sections 3 (Python) and 4 (Node) of THIRD_PARTY_NOTICES.md from the lockfiles.

    python3 scripts/third_party_notices.py           # rewrite the section in place
    python3 scripts/third_party_notices.py --check   # exit 1 if the section is out of date

The runtime set is what the image installs (`uv sync --frozen --no-dev`); the
development set is the `dev` extra minus the runtime set. Each set is exported
from uv.lock and installed with `uv pip install --no-deps --target` for Linux
x86_64, CPython 3.12, into a temporary directory, so the metadata and licence
files read below are the ones the image actually carries. Installing needs the
package index; nothing outside the temporary directories is written except the
notices file itself.

Section 4 is built by web_notices.py from web/pnpm-lock.yaml and needs the npm
registry. Sections 1, 2, 5 and 6 are kept byte for byte.
"""

from __future__ import annotations

import argparse
import csv
import email.parser
import pathlib
import re
import subprocess
import sys
import tempfile

import web_notices

ROOT = pathlib.Path(__file__).resolve().parents[1]
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
PLATFORM = "x86_64-manylinux_2_28"
PYTHON = "3.12"
START = "## 3. Python dependencies\n"
END = "## 4. Node dependencies"
# LICENSE, LICENCE.txt, LICENSE-MIT, COPYING, NOTICE.md; not modules such as license.py.
LICENCE_FILE = re.compile(
    r"^(?!.*\.(py|pyc|pyi|pyx|pxd|so|pyd|dll|dylib|js|mjs|ts|json|html|css)$)"
    r"(licen[cs]es?|copying|notice)([-._][a-z0-9]+)*$",
    re.I,
)


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def export(*flags: str) -> str:
    return subprocess.run(
        ["uv", "export", "--frozen", "--no-hashes", "--no-emit-project", "--no-header", *flags],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def install(requirements: str, target: pathlib.Path) -> None:
    req = target.parent / f"{target.name}.txt"
    req.write_text(requirements)
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--quiet",
            "--no-deps",
            "--target",
            str(target),
            "--python-platform",
            PLATFORM,
            "--python-version",
            PYTHON,
            "-r",
            str(req),
        ],
        cwd=ROOT,
        check=True,
    )


def licence_name(meta) -> str:
    expr = (meta.get("License-Expression") or "").strip()
    if expr:
        return expr
    lic = (meta.get("License") or "").strip()
    if lic and "\n" not in lic and len(lic) <= 80 and lic.upper() != "UNKNOWN":
        return lic
    classifiers = [
        c.split("::")[-1].strip()
        for c in meta.get_all("Classifier") or []
        if c.startswith("License ::") and c.count("::") >= 2
    ]
    return " OR ".join(dict.fromkeys(classifiers)) or "UNKNOWN"


def homepage(meta) -> str:
    if (meta.get("Home-page") or "").strip():
        return meta["Home-page"].strip()
    urls = []
    for item in meta.get_all("Project-URL") or []:
        label, _, url = item.partition(",")
        urls.append((label.strip().lower(), url.strip()))
    for wanted in (
        "homepage",
        "home",
        "source",
        "source code",
        "repository",
        "code",
        "documentation",
    ):
        for label, url in urls:
            if label == wanted:
                return url
    return urls[0][1] if urls else "UNKNOWN"


def licence_files(dist_info: pathlib.Path) -> list[pathlib.Path]:
    """Every licence file a distribution installs.

    That is anything under a ``licenses`` directory of the dist-info at any
    depth (PEP 639; vendored code often sits in ``licenses/vendor/<name>/``),
    a licence-named file at the top of the dist-info, and a licence-named file
    the distribution installs elsewhere according to its RECORD (code vendored
    inside the package directory, such as ``typer/_click/LICENSE.txt``).
    """
    dist_info = dist_info.resolve()
    root = dist_info.parent
    found = set()
    for p in dist_info.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(dist_info).parts
        if "licenses" in rel[:-1] or (len(rel) == 1 and LICENCE_FILE.match(p.name)):
            found.add(p)
    record = dist_info / "RECORD"
    if record.is_file():
        for row in csv.reader(record.read_text(encoding="utf-8").splitlines()):
            if not row or not row[0]:
                continue
            p = (root / row[0]).resolve()
            if (
                LICENCE_FILE.match(p.name)
                and p.is_file()
                and root in p.parents
                and dist_info not in p.parents
            ):
                found.add(p)
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())


def licence_text(dist_info: pathlib.Path) -> str:
    root = dist_info.parent.resolve()
    parts = []
    for p in licence_files(dist_info):
        body = p.read_text(encoding="utf-8", errors="replace").strip("\n")
        body = "\n".join(line.rstrip() for line in body.splitlines())
        if body.strip():
            parts.append((p.resolve().relative_to(root).as_posix(), body))
    if len(parts) == 1:
        return parts[0][1]
    return "\n\n".join(f"----- {name} -----\n\n{body}" for name, body in parts)


def read_dists(target: pathlib.Path) -> list[dict]:
    out = []
    for dist_info in sorted(target.glob("*.dist-info")):
        meta = email.parser.Parser().parsestr(
            (dist_info / "METADATA").read_text(encoding="utf-8", errors="replace")
        )
        out.append(
            {
                "name": meta["Name"],
                "version": meta["Version"],
                "licence": licence_name(meta),
                "homepage": homepage(meta),
                "text": licence_text(dist_info),
            }
        )
    return sorted(out, key=lambda d: d["name"].lower())


def fence(text: str) -> str:
    ticks = "`" * max(5, max((len(m) for m in re.findall(r"`+", text)), default=0) + 1)
    return f"{ticks}text\n{text}\n{ticks}"


def render(runtime: list[dict], dev: list[dict]) -> str:
    ids: dict[str, str] = {}
    users: dict[str, list[str]] = {}
    for d in runtime:
        if d["text"]:
            pid = ids.setdefault(d["text"], f"PY-{len(ids) + 1}")
            users.setdefault(pid, []).append(f"{d['name']} {d['version']}")
    rows = [
        "| "
        + " | ".join(
            (d["name"], d["version"], d["licence"], d["homepage"], ids.get(d["text"], "—"))
        )
        + " |"
        for d in runtime
    ]
    no_text = [d["name"] for d in runtime if not d["text"]]
    out = [
        START,
        f"### 3.1 Runtime packages installed in the image ({len(runtime)})\n",
        "| Package | Version | Licence | Homepage | Licence text |",
        "|---|---|---|---|---|",
        *rows,
        "",
    ]
    if no_text:
        out += [
            f"Packages whose distribution ships no licence file ({len(no_text)}): "
            f"{', '.join(no_text)}.",
            "For those under Apache-2.0, the licence text is identical to the Apache License 2.0 "
            "text reproduced",
            "below for other packages; for the others, see the package homepage.",
            "",
        ]
    out += [
        f"### 3.2 Development and documentation extras, not installed in the image ({len(dev)})\n",
        "| Package | Version | Licence |",
        "|---|---|---|",
        *[f"| {d['name']} | {d['version']} | {d['licence']} |" for d in dev],
        "",
        f"### 3.3 Licence texts of the runtime packages ({len(ids)} distinct texts)\n",
    ]
    for text, pid in ids.items():
        out += [f"#### Text {pid}\n", f"Used by: {', '.join(users[pid])}\n", fence(text), ""]
    return "\n".join(out) + "\n"


def build() -> str:
    with tempfile.TemporaryDirectory(prefix="hireex-notices-") as tmp:
        base = pathlib.Path(tmp)
        install(export("--no-dev"), base / "runtime")
        install(export("--all-extras"), base / "all")
        runtime = read_dists(base / "runtime")
        names = {norm(d["name"]) for d in runtime}
        dev = [d for d in read_dists(base / "all") if norm(d["name"]) not in names]
    current = NOTICES.read_text(encoding="utf-8")
    head, sep, rest = current.partition(START)
    if not sep or END not in rest:
        raise SystemExit("THIRD_PARTY_NOTICES.md: section 3 or 4 heading not found")
    tail = rest[rest.index(END) :]
    return web_notices.replace_section(head + render(runtime, dev) + tail)


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--check", action="store_true", help="exit 1 if the file is out of date")
    args = ap.parse_args()
    new = build()
    if args.check:
        if new != NOTICES.read_text(encoding="utf-8"):
            print(
                "THIRD_PARTY_NOTICES.md is out of date; "
                "run scripts/third_party_notices.py",
                file=sys.stderr,
            )
            return 1
        return 0
    NOTICES.write_text(new, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
