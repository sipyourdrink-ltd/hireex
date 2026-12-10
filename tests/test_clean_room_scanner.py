"""Provenance scanner contract for the clean-room repository.

The scanner compares the new tree against external reference corpora with
byte-exact and whitespace-normalized streaming hashes. First-party matches fail
the build; identical third-party files pass only when the manifest carries
pinned-upstream evidence. Dependency and generated directories never count as
source. Forbidden paths and forbidden content markers fail even without a
reference corpus.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCANNER_PATH = PROJECT_ROOT / "scripts" / "check_clean_room.py"
MANIFEST_PATH = PROJECT_ROOT / "docs" / "clean-room-manifest.json"
MARKER = "forbidden-legacy-marker"


def _load_scanner() -> ModuleType:
    assert SCANNER_PATH.is_file(), f"scanner is missing at {SCANNER_PATH}"
    spec = importlib.util.spec_from_file_location("check_clean_room", SCANNER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _manifest(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "schema_version": 1,
        "source_extensions": [".py", ".tsx", ".js", ".css"],
        "content_scan_extensions": [".py", ".tsx", ".js", ".css", ".md"],
        "excluded_directories": ["node_modules", ".venv", "out", "__pycache__"],
        "excluded_files": ["uv.lock", "*.map"],
        "content_scan_exclude": ["docs/clean-room-manifest.json"],
        "forbidden_paths": [".env", "*.pem", "*.key"],
        "forbidden_path_exceptions": [".env.example"],
        "forbidden_content_patterns": [
            {"id": "legacy-marker", "pattern": MARKER, "description": "legacy source"}
        ],
        "allowed_inputs": [],
    }
    base.update(overrides)
    return base


def test_scanner_detects_first_party_match_and_allows_pinned_upstream(tmp_path: Path) -> None:
    scanner = _load_scanner()
    reference = tmp_path / "reference"
    new_root = tmp_path / "new"
    _write(reference / "app" / "service.py", "def copied():\n    return 42\n")
    _write(new_root / "app" / "service.py", "def copied():\n    return 42\n")

    report = scanner.scan(new_root, [reference], _manifest())
    assert report.ok is False
    kinds = {finding.kind for finding in report.findings}
    assert "first_party_match" in kinds
    matched = [f for f in report.findings if f.kind == "first_party_match"]
    assert matched[0].path == "app/service.py"

    # Whitespace-only variation must not bypass the comparison.
    _write(reference / "app" / "other.py", "def spaced():\n    return 1\n")
    _write(new_root / "app" / "other.py", "def spaced():\n\t\treturn   1\n\n")
    report = scanner.scan(new_root, [reference], _manifest())
    whitespace = [f for f in report.findings if f.kind == "whitespace_variation_match"]
    assert [f.path for f in whitespace] == ["app/other.py"]

    # Dependency and build directories are not source.
    _write(reference / "lib" / "index.js", "export const pinned = 1;\n")
    _write(new_root / "node_modules" / "pkg" / "index.js", "export const pinned = 1;\n")
    report = scanner.scan(new_root, [reference], _manifest())
    assert not any("node_modules" in f.path for f in report.findings)
    assert report.scanned_files == 2

    # Identical pinned upstream requires explicit evidence in the manifest.
    _write(reference / "ui" / "button.tsx", "export function Button() {}\n")
    upstream_root = tmp_path / "upstream"
    button = upstream_root / "web" / "components" / "ui" / "button.tsx"
    _write(button, "export function Button() {}\n")
    allowlist = {
        "path": "web/components/ui/*",
        "origin": "third-party",
        "evidence": "shadcn 4.23.1 registry component",
    }
    with_evidence = scanner.scan(
        upstream_root,
        [reference],
        _manifest(allowed_inputs=[allowlist]),
    )
    assert with_evidence.ok is True
    assert [m.path for m in with_evidence.allowed_matches] == ["web/components/ui/button.tsx"]

    without_evidence = scanner.scan(
        upstream_root,
        [reference],
        _manifest(allowed_inputs=[dict(allowlist, evidence="")]),
    )
    assert without_evidence.ok is False
    assert "third_party_match_without_evidence" in {f.kind for f in without_evidence.findings}


def test_forbidden_paths_content_and_streaming_hash(tmp_path: Path) -> None:
    scanner = _load_scanner()
    new_root = tmp_path / "new"
    _write(new_root / "app" / "leak.py", f"# {MARKER}\nVALUE = 1\n")
    _write(new_root / ".env", "SECRET=should-never-ship\n")
    _write(new_root / ".env.example", "SECRET=\n")
    _write(new_root / "docs" / "clean-room-manifest.json", json.dumps({"x": MARKER}))
    _write(new_root / "node_modules" / "pkg" / ".env", "SECRET=ignored\n")

    report = scanner.scan(new_root, [], _manifest())
    assert report.ok is False
    kinds = {f.kind for f in report.findings}
    assert "forbidden_path" in kinds
    assert "forbidden_content" in kinds
    forbidden_paths = {f.path for f in report.findings if f.kind == "forbidden_path"}
    assert forbidden_paths == {".env"}
    content = [f for f in report.findings if f.kind == "forbidden_content"]
    assert content[0].path == "app/leak.py"
    assert content[0].line == 1
    assert content[0].rule == "legacy-marker"
    # The report records the rule, never the matched content.
    assert MARKER not in json.dumps(report.to_dict())

    report_again = scanner.scan(new_root, [], _manifest())
    assert report.to_dict() == report_again.to_dict()

    hashed = new_root / "app" / "leak.py"
    exact, normalized = scanner.stream_hashes(hashed)
    import hashlib

    assert exact == hashlib.sha256(hashed.read_bytes()).hexdigest()
    assert normalized == scanner.stream_hashes(hashed)[1]


def test_missing_reference_root_fails_loudly(tmp_path: Path) -> None:
    scanner = _load_scanner()
    new_root = tmp_path / "new"
    _write(new_root / "app" / "module.py", "VALUE = 1\n")

    report = scanner.scan(new_root, [tmp_path / "absent"], _manifest())
    assert report.ok is False
    assert [f.kind for f in report.findings] == ["reference_root_missing"]


@pytest.mark.parametrize(
    "relative_path",
    ["native/apple-foundation/Package.swift", "native/apple-foundation/Sources/Bridge.swift"],
)
def test_repository_manifest_scans_swift_sources(tmp_path: Path, relative_path: str) -> None:
    scanner = _load_scanner()
    manifest = scanner.load_allowlist(MANIFEST_PATH)
    reference = tmp_path / "reference"
    new_root = tmp_path / "new"
    source = "func respond() -> String {\n    return \"ready\"\n}\n"
    _write(reference / relative_path, source)
    _write(new_root / relative_path, source)

    exact = scanner.scan(new_root, [reference], manifest)
    assert exact.scanned_files == 1
    assert exact.ok is False
    assert [(f.kind, f.path) for f in exact.findings] == [
        ("first_party_match", relative_path)
    ]

    _write(new_root / relative_path, "func respond() -> String { return \"ready\" }\n")
    normalized = scanner.scan(new_root, [reference], manifest)
    assert normalized.ok is False
    assert [(f.kind, f.path) for f in normalized.findings] == [
        ("whitespace_variation_match", relative_path)
    ]

    # Keep the repository's actual extension and path policy. Only the marker
    # changes so this fixture cannot itself contain a forbidden repository marker.
    manifest["forbidden_content_patterns"] = [
        {"id": "swift-fixture-marker", "pattern": MARKER, "description": "fixture"}
    ]
    _write(new_root / relative_path, f"// {MARKER}\n{source}")
    content = scanner.scan(new_root, [], manifest)
    assert content.ok is False
    assert [(f.kind, f.path, f.line, f.rule) for f in content.findings] == [
        ("forbidden_content", relative_path, 1, "swift-fixture-marker")
    ]
    assert MARKER not in json.dumps(content.to_dict())


def test_repository_manifest_is_valid_and_covers_third_party_ui() -> None:
    scanner = _load_scanner()
    allowlist = scanner.load_allowlist(MANIFEST_PATH)

    assert allowlist["schema_version"] == 1
    for key in (
        "source_extensions",
        "content_scan_extensions",
        "excluded_directories",
        "forbidden_paths",
        "forbidden_content_patterns",
        "allowed_inputs",
    ):
        assert allowlist[key], f"manifest is missing {key}"

    for extension in (".py", ".tsx", ".js", ".css", "Dockerfile"):
        assert extension in allowlist["source_extensions"]
    for directory in ("node_modules", ".venv", ".git", "out", "__pycache__"):
        assert directory in allowlist["excluded_directories"]

    patterns = [entry["pattern"] for entry in allowlist["forbidden_content_patterns"]]
    assert any("ghcr" in pattern for pattern in patterns)
    assert any("Volumes" in pattern for pattern in patterns)
    assert any("/Users/" in pattern for pattern in patterns)
    assert any("/home/" in pattern for pattern in patterns)
    # Runtime paths do not exempt entire deployment files from other findings.
    assert "volumes/functions/main/index.ts" not in allowlist["content_scan_exclude"]
    assert "Dockerfile" not in allowlist["content_scan_exclude"]
    assert all(entry["description"] for entry in allowlist["forbidden_content_patterns"])

    ui_entries = [
        entry
        for entry in allowlist["allowed_inputs"]
        if entry["path"].startswith("web/components/ui/")
    ]
    assert ui_entries, "third-party shadcn components need a manifest entry"
    for entry in allowlist["allowed_inputs"]:
        assert entry["origin"] == "third-party"
        assert entry["evidence"].strip(), f"allowed input {entry['path']} lacks evidence"


def test_forbidden_developer_home_paths_are_detected(tmp_path: Path) -> None:
    scanner = _load_scanner()
    allowlist = scanner.load_allowlist(MANIFEST_PATH)

    new_root = tmp_path / "new"
    # Split literals: monkeypatch.setenv-style strings here would otherwise
    # trip the very rules this test proves, when the repo tree is scanned.
    _write(new_root / "app" / "leak_macos.py", 'BIN = "' + "/Users" + '/sasha/tooling/bin/x"\n')
    _write(new_root / "app" / "leak_linux.py", 'BIN = "' + "/home" + '/someuser/tooling/bin/x"\n')
    report = scanner.scan(new_root, [], allowlist)
    assert report.ok is False
    rules = {finding.rule for finding in report.findings if finding.kind == "forbidden_content"}
    assert "developer-home-path-macos" in rules
    assert "developer-home-path-linux" in rules
    paths = {finding.path for finding in report.findings if finding.kind == "forbidden_content"}
    assert paths == {"app/leak_macos.py", "app/leak_linux.py"}
    serialized = json.dumps(report.to_dict())
    assert "/Users" + "/sasha" not in serialized
    assert "/home" + "/someuser" not in serialized

    # Container home directories are not developer homes.
    clean_root = tmp_path / "clean"
    _write(
        clean_root / "volumes" / "functions" / "main" / "index.ts",
        "const p = `" + "/home" + "/deno/functions/x`\n",
    )
    _write(clean_root / "Dockerfile", "useradd --home-dir " + "/home" + "/hireex \\\n")
    _write(clean_root / "README.md", "no developer paths here\n")
    allowlist = dict(allowlist)
    clean_report = scanner.scan(clean_root, [], allowlist)
    content = [f for f in clean_report.findings if f.kind == "forbidden_content"]
    assert not content, [f.to_dict() for f in content]
    assert clean_report.ok is True, clean_report.to_dict()

    # Both deployment files remain scanned for unrelated developer-home paths.
    for path in ("Dockerfile", "volumes/functions/main/index.ts"):
        _write(clean_root / path, "# " + "/home" + "/someuser/private/tool\n")
    report = scanner.scan(clean_root, [], allowlist)
    assert report.ok is False
    assert {f.path for f in report.findings if f.kind == "forbidden_content"} == {
        "Dockerfile", "volumes/functions/main/index.ts"
    }


def test_repository_tree_passes_without_reference_corpora() -> None:
    scanner = _load_scanner()
    allowlist = scanner.load_allowlist(MANIFEST_PATH)
    report = scanner.scan(PROJECT_ROOT, [], allowlist)
    assert report.ok is True, report.to_dict()


def test_cli_writes_machine_readable_report(tmp_path: Path) -> None:
    scanner = _load_scanner()
    new_root = tmp_path / "new"
    _write(new_root / "app" / "module.py", "VALUE = 1\n")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(_manifest()), encoding="utf-8")
    output = tmp_path / "report.json"

    exit_code = scanner.main(
        [
            "--root",
            str(new_root),
            "--manifest",
            str(manifest),
            "--json",
            str(output),
        ]
    )
    assert exit_code == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["scanned_files"] == 1

    _write(new_root / "leak.py", f"# {MARKER}\n")
    exit_code = scanner.main(
        ["--root", str(new_root), "--manifest", str(manifest), "--json", str(output)]
    )
    assert exit_code == 1
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["ok"] is False
    assert payload["findings"][0]["kind"] == "forbidden_content"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
