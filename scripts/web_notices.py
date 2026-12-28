"""Section 4 (Node packages of `web/`) of THIRD_PARTY_NOTICES.md.

The package set comes from web/pnpm-lock.yaml alone, so it is the same on every
operating system. Names, licences and licence texts are read from the exact
package archive named by the lockfile (downloaded from the npm registry and
checked against the lockfile integrity hash), not from a local node_modules.

Used by scripts/third_party_notices.py and tests/test_third_party_notices.py.
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import io
import json
import pathlib
import re
import tarfile
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
LOCK = ROOT / "web" / "pnpm-lock.yaml"
REGISTRY = "https://registry.npmjs.org"

# Development dependencies whose code is written into the built web UI: their
# CSS is imported by web/app/globals.css.
BUILD_OUTPUT = ("shadcn", "tailwindcss")
# Code that Next.js carries inside its own package and writes into the static
# export. It is not a lockfile entry, so version and integrity are pinned here;
# the version is printed in the banner of the emitted polyfill chunk.
EMBEDDED = {
    "core-js@3.38.1": (
        "sha512-OP35aUorbU3Zvlx7pjsFdu1rGNnD4pgw/CWoYzRY3t2EzoVT7shKHY1dlAy3f41cGIO7ZDPQimhGFTlEYkG/Hw=="
    ),
}
# Directories of next/dist/compiled that appear in the static export.
NEXT_COMPILED = ("process", "react", "react-dom", "react-server-dom-turbopack", "scheduler")
LICENCE_FILE = re.compile(
    r"^(?!.*\.(js|mjs|cjs|ts|json|html|css|map)$)(licen[cs]es?|copying|notice)([-._][a-z0-9]+)*$",
    re.I,
)
START = "## 4. Node dependencies of `web/`\n"
END = "## 5. Web fonts"


def _lock() -> dict:
    documents = yaml.safe_load_all(LOCK.read_text(encoding="utf-8"))
    return next(
        d for d in documents if d and d.get("importers", {}).get(".", {}).get("dependencies")
    )


def _key(name: str, version: str) -> str:
    """Snapshot key for a dependency edge; aliases already carry the real name."""
    return version if "@" in version.split("(", 1)[0] else f"{name}@{version}"


def _split(key: str) -> tuple[str, str]:
    name, _, version = key.split("(", 1)[0].rpartition("@")
    return name, version


def lock_sets() -> tuple[list[str], list[str], list[str]]:
    """(portable production, platform-specific production, build output) `name@version` keys.

    The production set is every package reachable from `dependencies`, including
    optional ones for every platform. A direct development dependency is not
    followed when it is only reached as a peer of a production package.
    """
    lock = _lock()
    importer = lock["importers"]["."]
    production = importer["dependencies"]
    development = importer.get("devDependencies", {})
    seen: set[str] = set()
    stack = [_key(n, d["version"]) for n, d in production.items()]
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        snapshot = lock["snapshots"][key] or {}
        for field in ("dependencies", "optionalDependencies"):
            for name, version in (snapshot.get(field) or {}).items():
                if name in development and name not in production:
                    continue
                stack.append(_key(name, version))
    portable, native = set(), set()
    for key in seen:
        plain = "@".join(_split(key))
        meta = lock["packages"][plain]
        (native if {"os", "cpu", "libc"} & set(meta) else portable).add(plain)
    built = {
        "@".join(_split(_key(n, development[n]["version"]))) for n in BUILD_OUTPUT
    } | set(EMBEDDED)
    return sorted(portable), sorted(native), sorted(built - portable - native)


def _fetch(key: str, integrity: str) -> bytes:
    name, version = _split(key)
    url = f"{REGISTRY}/{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz"
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed https host
        data = response.read()
    algorithm, _, expected = integrity.partition("-")
    if base64.b64encode(hashlib.new(algorithm, data).digest()).decode() != expected:
        raise SystemExit(f"{key}: downloaded archive does not match the lockfile integrity")
    return data


def _person(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("name")
    return str(value or "").strip()


def read_package(key: str, integrity: str) -> dict:
    """Metadata and licence files of one package, read from its archive in memory."""
    manifest: dict = {}
    files: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(_fetch(key, integrity)), mode="r:gz") as archive:
        for member in archive.getmembers():
            parts = member.name.split("/")[1:]
            if not member.isfile() or not parts:
                continue
            embedded = (
                _split(key)[0] == "next"
                and parts[:2] == ["dist", "compiled"]
                and len(parts) == 4
                and parts[2] in NEXT_COMPILED
            )
            top_licence = len(parts) == 1 and LICENCE_FILE.match(parts[0])
            nested = parts[0].lower() in ("licenses", "licences") and len(parts) > 1
            if parts == ["package.json"]:
                manifest = json.load(archive.extractfile(member))
            elif top_licence or nested or (embedded and LICENCE_FILE.match(parts[-1])):
                body = archive.extractfile(member).read().decode("utf-8", errors="replace")
                body = "\n".join(line.rstrip() for line in body.strip("\n").splitlines())
                if body:
                    files["/".join(parts)] = body
    licence = manifest.get("license") or " OR ".join(
        item.get("type", "") for item in manifest.get("licenses") or []
    )
    if isinstance(licence, dict):
        licence = licence.get("type")
    repository = manifest.get("repository")
    if isinstance(repository, dict):
        repository = repository.get("url")
    homepage = manifest.get("homepage") or str(repository or "").removeprefix("git+")
    if len(files) == 1:
        text = next(iter(files.values()))
    else:
        text = "\n\n".join(f"----- {n} -----\n\n{files[n]}" for n in sorted(files))
    name, version = _split(key)
    return {
        "name": name,
        "version": version,
        "licence": str(licence or "UNKNOWN"),
        "homepage": homepage or f"https://www.npmjs.com/package/{name}",
        "author": _person(manifest.get("author")),
        "text": text,
    }


def _fence(text: str) -> str:
    ticks = "`" * max(5, max((len(m) for m in re.findall(r"`+", text)), default=0) + 1)
    return f"{ticks}text\n{text}\n{ticks}"


def render(sections: list[list[dict]]) -> str:
    portable, native, built = sections
    ids: dict[str, str] = {}
    users: dict[str, list[str]] = {}
    for package in (*portable, *native, *built):
        if package["text"]:
            tid = ids.setdefault(package["text"], f"JS-{len(ids) + 1}")
            users.setdefault(tid, []).append(f"{package['name']} {package['version']}")

    def table(packages: list[dict]) -> list[str]:
        return [
            "| Package | Version | Licence | Homepage | Licence text |",
            "|---|---|---|---|---|",
            *[
                f"| {p['name']} | {p['version']} | {p['licence']} | {p['homepage']} "
                f"| {ids.get(p['text'], '—')} |"
                for p in packages
            ],
            "",
        ]

    out = [
        START,
        "The Lite image contains only the static export of `web/`, which bundles client code",
        "from part of the set below; the separate web image (`web/Dockerfile`) also carries",
        "server packages. The whole production set of `web/pnpm-lock.yaml` is listed, for",
        "every platform, so the list may name more than one image holds. Development",
        "dependencies that put nothing into the built UI are not distributed and not listed.",
        "",
        f"### 4.1 Production dependency closure ({len(portable)})\n",
        *table(portable),
        f"### 4.2 Platform-specific production packages ({len(native)})\n",
        "Native binaries; a build installs only those that match its operating system and CPU.\n",
        *table(native),
        f"### 4.3 Build tools and embedded code present in the built UI ({len(built)})\n",
        "Development dependencies whose CSS is written into the UI, and code that Next.js",
        "embeds in its own package.\n",
        *table(built),
    ]
    silent = [p for p in (*portable, *native, *built) if not p["text"]]
    if silent:
        out += [
            f"Packages whose archive ships no licence file ({len(silent)}). The licence named",
            "in the package metadata applies; see the homepage for its text.\n",
            *[
                f"- {p['name']} {p['version']}: {p['licence']}"
                + (f", author: {p['author']}" if p["author"] else "")
                for p in silent
            ],
            "",
        ]
    out += [f"### 4.4 Licence texts ({len(ids)} distinct texts)\n"]
    for text, tid in ids.items():
        out += [f"#### Text {tid}\n", f"Used by: {', '.join(users[tid])}\n", _fence(text), ""]
    return "\n".join(out) + "\n"


def build_section() -> str:
    packages = _lock()["packages"]
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        sections = [
            list(
                pool.map(
                    lambda key: read_package(
                        key, EMBEDDED.get(key) or packages[key]["resolution"]["integrity"]
                    ),
                    keys,
                )
            )
            for keys in lock_sets()
        ]
    return render(sections)


def replace_section(current: str) -> str:
    head, sep, rest = current.partition(START)
    if not sep or END not in rest:
        raise SystemExit("THIRD_PARTY_NOTICES.md: section 4 or 5 heading not found")
    return head + build_section() + rest[rest.index(END) :]
