"""Release contract: installer negatives/positives and CI workflow guarantees.

These tests use synthetic `docker` and `curl` stubs, so they run without a Docker
engine. They exercise the real `install.sh` control flow: platform and checksum
refusal, strict pinned-digest validation and selection (in memory, no temp
file), archive-load digest semantics, ownership-safe volume/container cleanup,
bounded health probes, opt-in same-volume upgrade, health/static checks before
success. Workflow tests execute the release gate body against `gh`/`git`
fixtures, proving literal-name matching, complete pagination, and that
non-success is superseded only by a successful rerun started after it ended.
Workflow assertions also prove the image workflow builds both architectures
without pushing, and the release workflow validates the tag and requires green
CI on the exact tagged SHA before login/build publish.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import textwrap
import tomllib
from datetime import datetime, timedelta
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
INSTALLER = PROJECT_ROOT / "install.sh"
_APP_VERSION = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
    "project"
]["version"]
WORKFLOWS = PROJECT_ROOT / ".github" / "workflows"

VALID_DIGEST = "sha256:" + "a" * 64
OTHER_DIGEST = "sha256:" + "b" * 64

DOCKER_STUB = textwrap.dedent(
    """\
    #!/bin/sh
    state="${STUB_STATE:?}"
    echo "docker $*" >> "$state/calls.log"
    command=$1
    shift || true
    case "$command" in
        info)
            [ -e "$state/engine_down" ] && exit 1
            exit 0
            ;;
        container)
            subcommand=$1
            case "$subcommand" in
                inspect)
                    if [ -e "$state/container_exists" ]; then
                        exit 0
                    fi
                    case "$*" in
                        *State.Running*) echo "true"; exit 0 ;;
                    esac
                    exit 1
                    ;;
            esac
            exit 0
            ;;
        volume)
            if [ "$1" = "inspect" ]; then
                [ -e "$state/volume_exists" ] && exit 0
                exit 1
            fi
            exit 0
            ;;
        image)
            case "$*" in
                *Architecture*) cat "$state/image_platform" 2>/dev/null || echo amd64 ;;
                *RepoDigests*)
                    if [ -n "${STUB_REPO_DIGEST:-}" ]; then
                        printf '%s\\n' "$STUB_REPO_DIGEST"
                    fi
                    ;;
            esac
            exit 0
            ;;
        run)
            [ -e "$state/run_fails" ] && exit 1
            echo "container-id"
            exit 0
            ;;
        buildx)
            if [ -e "$state/no_buildx" ]; then
                exit 1
            fi
            if [ "$1" = "imagetools" ] && [ "$2" = "inspect" ]; then
                printf 'Name: ghcr.io/sipyourdrink-ltd/hireex-oss:v0.1.0\\n'
                printf 'Digest: %s\\n' "${STUB_MANIFEST_DIGEST:-}"
            fi
            exit 0
            ;;
        *)
            exit 0
            ;;
    esac
    """
)

CURL_STUB = textwrap.dedent(
    """\
    #!/bin/sh
    url=
    for argument in "$@"; do
        url=$argument
    done
    if [ -e "${STUB_STATE:?}/unhealthy" ]; then
        exit 7
    fi
    case "$url" in
        */api/healthz*)
            printf '{"status":"ready","ready":true,"checks":{}}'
            ;;
        *)
            printf '<!doctype html><title>Hireex</title>'
            ;;
    esac
    """
)


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture()
def stub_environment(tmp_path: Path) -> tuple[dict[str, str], Path]:
    state = tmp_path / "state"
    state.mkdir()
    (state / "image_platform").write_text("amd64\n", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(bin_dir / "docker", DOCKER_STUB)
    _write_executable(bin_dir / "curl", CURL_STUB)
    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{bin_dir}:{environment.get('PATH', '')}",
            "STUB_STATE": str(state),
            "HIREEX_PLATFORM": "amd64",
            "HIREEX_HEALTH_TIMEOUT": "2",
            "HIREEX_PORT": "8080",
            "HIREEX_CONTAINER": "hireex",
            "HIREEX_VOLUME": "hireex-lite-data",
        }
    )
    return environment, state


def _install(environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(INSTALLER)],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _calls(state: Path) -> str:
    log = state / "calls.log"
    return log.read_text(encoding="utf-8") if log.exists() else ""


def test_installer_requires_a_running_local_engine(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    (state / "engine_down").touch()
    result = _install(environment)
    assert result.returncode != 0
    assert "Docker engine is not running" in result.stderr


def test_installer_rejects_wrong_platform(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, _ = stub_environment
    environment["HIREEX_PLATFORM"] = "riscv64"
    result = _install(environment)
    assert result.returncode != 0
    assert "unsupported platform riscv64" in result.stderr
    assert "docker pull" not in _calls(
        stub_environment[1]
    )
    assert "docker load" not in _calls(stub_environment[1])


def test_installer_rejects_wrong_archive_checksum(
    stub_environment: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, state = stub_environment
    archive = tmp_path / "hireex-image.tar"
    archive.write_bytes(b"not-a-real-image")
    environment["HIREEX_ARCHIVE"] = str(archive)
    environment["HIREEX_CHECKSUM"] = "0" * 64
    result = _install(environment)
    assert result.returncode != 0
    assert "checksum mismatch" in result.stderr
    assert "docker load" not in _calls(state)


def test_installer_never_overwrites_an_existing_container_or_volume(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    (state / "container_exists").touch()
    result = _install(environment)
    assert result.returncode != 0
    assert "already exists" in result.stderr
    assert "docker run" not in _calls(state)

    (state / "container_exists").unlink()
    (state / "volume_exists").touch()
    result = _install(environment)
    assert result.returncode != 0
    assert "already exists" in result.stderr
    assert "docker run" not in _calls(state)


def test_installer_removes_the_container_when_it_is_unhealthy(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    (state / "unhealthy").touch()
    result = _install(environment)
    assert result.returncode != 0
    assert "did not become healthy" in result.stderr
    calls = _calls(state)
    assert "docker rm -f hireex" in calls
    assert "docker volume rm hireex-lite-data" in calls


def test_installer_reports_a_failed_container_start(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    (state / "run_fails").touch()
    result = _install(environment)
    assert result.returncode != 0
    assert "could not be started" in result.stderr
    calls = _calls(state)
    # This run's docker run failed, so the container could not be created by
    # this run and must never be deleted by cleanup.
    assert "docker rm -f" not in calls
    assert "docker volume rm hireex-lite-data" in calls


def test_installer_success_prints_the_ready_url_for_the_selected_platform(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    environment["HIREEX_PLATFORM"] = "arm64"
    environment["HIREEX_REMOVED_BOARDS"] = "greenhouse:sample, lever:another"
    environment["HIREEX_CONTACT"] = "ops@example.org"
    result = _install(environment)
    assert result.returncode == 0, result.stderr
    assert "Open http://localhost:8080" in result.stdout
    calls = _calls(state)
    assert (
        "docker pull --platform linux/arm64 "
        f"ghcr.io/sipyourdrink-ltd/hireex-oss:v{_APP_VERSION}"
    ) in calls
    assert "docker volume create hireex-lite-data" in calls
    assert "docker run -d --pull=never " in calls
    assert "-p 127.0.0.1:8080:8080" in calls
    assert "-e HIREEX_REMOVED_BOARDS " in calls
    assert "-e HIREEX_CONTACT " in calls
    assert "ops@example.org" not in calls
    # A successful install is never torn down.
    assert "docker rm -f" not in calls
    assert "docker volume rm" not in calls


def test_installer_defaults_to_published_version_not_latest() -> None:
    installer = INSTALLER.read_text(encoding="utf-8")
    assert f"VERSION=${{HIREEX_VERSION:-v{_APP_VERSION}}}" in installer
    assert "VERSION=${HIREEX_VERSION:-latest}" not in installer


def test_installer_accepts_a_multiarch_manifest_digest(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, _state = stub_environment
    environment["HIREEX_IMAGE_DIGEST"] = VALID_DIGEST
    environment["STUB_REPO_DIGEST"] = (
        f"ghcr.io/sipyourdrink-ltd/hireex-oss@{OTHER_DIGEST}"
    )
    environment["STUB_MANIFEST_DIGEST"] = VALID_DIGEST
    result = _install(environment)
    assert result.returncode == 0, result.stderr


def test_installer_accepts_a_whole_repo_digest_match(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, _state = stub_environment
    environment["HIREEX_IMAGE_DIGEST"] = VALID_DIGEST
    environment["STUB_REPO_DIGEST"] = (
        f"ghcr.io/sipyourdrink-ltd/hireex-oss@{VALID_DIGEST}\n"
        f"ghcr.io/other/image@{OTHER_DIGEST}"
    )
    result = _install(environment)
    assert result.returncode == 0, result.stderr


def test_installer_uses_no_predictable_temp_file_for_digest_comparison() -> None:
    installer = INSTALLER.read_text(encoding="utf-8")
    assert "TMPDIR" not in installer
    assert "hireex-digest-check" not in installer
    assert "$$" not in installer
    assert "/tmp/" not in installer


@pytest.mark.parametrize(
    "bad_digest",
    [
        "sha256:" + "a" * 63,  # truncated
        "sha256:" + "a" * 65,  # too long
        "sha256:" + "A" * 64,  # uppercase hex
        "sha256:" + "g" * 64,  # non-hex
        "a" * 64,  # missing sha256: prefix
        "SHA256:" + "a" * 64,  # uppercase prefix
        "sha256:manifest",  # placeholder
    ],
)
def test_installer_rejects_malformed_image_digest_before_any_pull_or_load(
    stub_environment: tuple[dict[str, str], Path], bad_digest: str
) -> None:
    environment, state = stub_environment
    environment["HIREEX_IMAGE_DIGEST"] = bad_digest
    environment["STUB_MANIFEST_DIGEST"] = VALID_DIGEST
    environment["STUB_REPO_DIGEST"] = (
        f"ghcr.io/sipyourdrink-ltd/hireex-oss@{VALID_DIGEST}"
    )
    # Archive request must also fail validation before any image is loaded:
    # point at a real file with the (unused) placeholder checksum.
    archive = __import__("pathlib").Path(str(state)) / "x.tar"
    archive.write_bytes(b"not-a-real-image")
    environment["HIREEX_ARCHIVE"] = str(archive)
    environment["HIREEX_CHECKSUM"] = "0" * 64
    result = _install(environment)
    assert result.returncode != 0
    assert "HIREEX_IMAGE_DIGEST" in result.stderr or "digest" in result.stderr
    calls = _calls(state)
    assert "docker pull" not in calls
    assert "docker load" not in calls
    assert "docker run" not in calls


def test_installer_rejects_a_substring_of_the_real_digest(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    # A well-formed digest that is merely a substring (prefix) of the
    # pulled image's real RepoDigest must not match.
    environment["HIREEX_IMAGE_DIGEST"] = "sha256:" + "a" * 32
    environment["STUB_REPO_DIGEST"] = (
        f"ghcr.io/sipyourdrink-ltd/hireex-oss@{VALID_DIGEST}"
    )
    environment["STUB_MANIFEST_DIGEST"] = OTHER_DIGEST
    result = _install(environment)
    assert result.returncode != 0
    assert "docker run" not in _calls(state)


def test_installer_rejects_well_formed_but_wrong_repo_and_manifest_digest(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    environment["HIREEX_IMAGE_DIGEST"] = VALID_DIGEST
    environment["STUB_REPO_DIGEST"] = (
        f"ghcr.io/sipyourdrink-ltd/hireex-oss@{OTHER_DIGEST}"
    )
    environment["STUB_MANIFEST_DIGEST"] = OTHER_DIGEST
    result = _install(environment)
    assert result.returncode != 0
    assert "docker run" not in _calls(state)


def test_installer_archive_digest_fails_honestly_against_remote_manifest(
    stub_environment: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, state = stub_environment
    import hashlib

    archive = tmp_path / "hireex-image.tar"
    archive.write_bytes(b"not-a-real-image")
    environment["HIREEX_ARCHIVE"] = str(archive)
    environment["HIREEX_CHECKSUM"] = hashlib.sha256(
        b"not-a-real-image"
    ).hexdigest()
    environment["HIREEX_IMAGE_DIGEST"] = VALID_DIGEST
    # Remote manifest claims the pinned digest but the loaded image exposes no
    # RepoDigest — remote manifest is not proof of the loaded archive bits.
    environment["STUB_REPO_DIGEST"] = ""
    environment["STUB_MANIFEST_DIGEST"] = VALID_DIGEST
    result = _install(environment)
    assert result.returncode != 0, "archive+digest must not be treated as proven"
    assert "docker pull" not in _calls(state)


def test_installer_archive_digest_no_buildx_mismatch_still_fails(
    stub_environment: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, state = stub_environment
    import hashlib

    archive = tmp_path / "hireex-image.tar"
    archive.write_bytes(b"not-a-real-image")
    environment["HIREEX_ARCHIVE"] = str(archive)
    environment["HIREEX_CHECKSUM"] = hashlib.sha256(
        b"not-a-real-image"
    ).hexdigest()
    environment["HIREEX_IMAGE_DIGEST"] = VALID_DIGEST
    environment["STUB_REPO_DIGEST"] = (
        f"ghcr.io/sipyourdrink-ltd/hireex-oss@{OTHER_DIGEST}"
    )
    (state / "no_buildx").touch()
    result = _install(environment)
    assert result.returncode != 0
    assert "docker pull" not in _calls(state)


def test_installer_archive_digest_verifies_loaded_image_not_remote_manifest(
    stub_environment: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, state = stub_environment
    import hashlib

    archive = tmp_path / "hireex-image.tar"
    archive.write_bytes(b"not-a-real-image")
    environment["HIREEX_ARCHIVE"] = str(archive)
    environment["HIREEX_CHECKSUM"] = hashlib.sha256(
        b"not-a-real-image"
    ).hexdigest()
    environment["HIREEX_IMAGE_DIGEST"] = VALID_DIGEST
    environment["STUB_REPO_DIGEST"] = (
        f"ghcr.io/sipyourdrink-ltd/hireex-oss@{VALID_DIGEST}"
    )
    result = _install(environment)
    assert result.returncode == 0, result.stderr
    calls = _calls(state)
    assert "docker load" in calls
    assert "docker pull" not in calls


def test_installer_pulls_by_digest_when_pinned(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    environment["HIREEX_IMAGE_DIGEST"] = VALID_DIGEST
    environment["STUB_REPO_DIGEST"] = (
        f"ghcr.io/sipyourdrink-ltd/hireex-oss@{VALID_DIGEST}"
    )
    result = _install(environment)
    assert result.returncode == 0, result.stderr
    calls = _calls(state)
    assert (
        "docker pull --platform linux/amd64 "
        f"ghcr.io/sipyourdrink-ltd/hireex-oss@{VALID_DIGEST}"
    ) in calls


def test_installer_archive_stays_tag_based_not_digest_pull(
    stub_environment: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, state = stub_environment
    archive = tmp_path / "hireex-image.tar"
    archive.write_bytes(b"not-a-real-image")
    import hashlib

    environment["HIREEX_ARCHIVE"] = str(archive)
    environment["HIREEX_CHECKSUM"] = hashlib.sha256(
        b"not-a-real-image"
    ).hexdigest()
    result = _install(environment)
    assert result.returncode == 0, result.stderr
    calls = _calls(state)
    assert "docker load" in calls
    assert "docker pull" not in calls
    assert "docker run -d --pull=never " in calls


def test_installer_reuse_volume_opt_in_succeeds_without_recreating(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    (state / "volume_exists").touch()
    environment["HIREEX_REUSE_VOLUME"] = "1"
    result = _install(environment)
    assert result.returncode == 0, result.stderr
    calls = _calls(state)
    assert "docker volume create hireex-lite-data" not in calls
    assert "docker volume rm" not in calls
    assert "docker rm -f" not in calls


def test_installer_reuse_volume_still_refuses_existing_container(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    (state / "container_exists").touch()
    environment["HIREEX_REUSE_VOLUME"] = "1"
    result = _install(environment)
    assert result.returncode != 0
    assert "already exists" in result.stderr
    assert "docker run" not in _calls(state)


def test_installer_refuses_existing_volume_by_default(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    (state / "volume_exists").touch()
    environment.pop("HIREEX_REUSE_VOLUME", None)
    result = _install(environment)
    assert result.returncode != 0
    assert "already exists" in result.stderr


def test_installer_reused_volume_is_never_deleted_on_cleanup(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    (state / "volume_exists").touch()
    (state / "unhealthy").touch()
    environment["HIREEX_REUSE_VOLUME"] = "1"
    result = _install(environment)
    assert result.returncode != 0
    calls = _calls(state)
    assert "docker rm -f hireex" in calls
    assert "docker volume rm" not in calls


@pytest.mark.parametrize(
    "bad_timeout", ["abc", "0", "-5", "1.5", "12s", " 10", "10 ", "999999999999999999999"]
)
def test_installer_rejects_malformed_health_timeout_before_any_docker_work(
    stub_environment: tuple[dict[str, str], Path], bad_timeout: str
) -> None:
    environment, state = stub_environment
    environment["HIREEX_HEALTH_TIMEOUT"] = bad_timeout
    result = _install(environment)
    assert result.returncode != 0
    assert "HIREEX_HEALTH_TIMEOUT" in result.stderr
    calls = _calls(state)
    assert "docker volume create" not in calls
    assert "docker run" not in calls
    assert "docker pull" not in calls


def test_installer_traps_int_and_term_for_cleanup() -> None:
    installer = INSTALLER.read_text(encoding="utf-8")
    assert "trap" in installer
    assert "INT" in installer
    assert "TERM" in installer


def test_installer_bounds_every_curl_with_connect_and_max_time() -> None:
    installer = INSTALLER.read_text(encoding="utf-8")
    executable = [
        line
        for line in installer.splitlines()
        if "curl -fsS" in line and not line.strip().startswith("#")
    ]
    assert len(executable) == 2, executable
    for line in executable:
        assert "--connect-timeout" in line
        assert "--max-time" in line


def test_installer_requires_http_200_and_readiness_markers() -> None:
    installer = INSTALLER.read_text(encoding="utf-8")
    # curl -f makes any non-200 response a failure for both endpoints.
    assert installer.count("curl -fsS") >= 2
    assert '"ready": *true' in installer
    assert "Hireex" in installer


REQUIRED_JOBS = (
    "Backend lint, types and tests",
    "Migrations on fresh PostgreSQL 17",
    "Frontend lint, types, tests and static export",
    "Clean-room provenance scanner and shell syntax",
    "Build and smoke (amd64)",
    "Build and smoke (arm64)",
)

GH_STUB = textwrap.dedent(
    """\
    #!/bin/sh
    state="${STUB_STATE:?}"
    echo "gh $*" >> "$state/calls.log"
    case "$*" in
        *"check-runs"*)
            cat "$state/checks.json"
            ;;
    esac
    exit "${STUB_GH_EXIT:-0}"
    """
)

GIT_STUB = textwrap.dedent(
    """\
    #!/bin/sh
    state="${STUB_STATE:?}"
    echo "git $*" >> "$state/calls.log"
    case "$*" in
        "rev-list"*) echo "0123456789abcdef0123456789abcdef01234567" ;;
    esac
    exit 0
    """
)

FAKE_SHA = "0123456789abcdef0123456789abcdef01234567"
EARLY = "2026-12-01T00:00:00Z"
LATE = "2026-12-02T00:00:00Z"


def _extract_gate_body() -> str:
    """Extract the executable run body; tests exercise the actual workflow."""
    workflow = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    section = workflow.split("Require green CI on the exact tagged commit", 1)[1]
    block = section.split("\n        run: |", 1)[1]
    lines: list[str] = []
    for line in block.splitlines():
        if line.startswith("          "):
            lines.append(line[len("          "):])
        elif not line.strip():
            lines.append("")
        else:
            break
    return "\n".join(lines) + "\n"


def _run_snapshot(
    tmp_path: Path, payload: object, *, gh_exit: int = 0
) -> subprocess.CompletedProcess[str]:
    state = tmp_path / "gate-state"
    state.mkdir()
    content = payload if isinstance(payload, str) else json.dumps(payload)
    (state / "checks.json").write_text(content, encoding="utf-8")
    bin_dir = tmp_path / "gate-bin"
    bin_dir.mkdir()
    _write_executable(bin_dir / "gh", GH_STUB)
    _write_executable(bin_dir / "git", GIT_STUB)
    script = tmp_path / "gate.sh"
    script.write_text(
        _extract_gate_body().replace("${{ github.repository }}", "owner/repo"),
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{bin_dir}:{environment.get('PATH', '')}",
            "STUB_STATE": str(state),
            "STUB_GH_EXIT": str(gh_exit),
            "TAG": "v0.1.0",
            "GH_TOKEN": "test-only-not-a-real-token",
        }
    )
    return subprocess.run(
        ["bash", str(script)],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _timestamped(entries: list[tuple[str, str, str | None, str | None]]) -> list[dict]:
    runs = []
    for name, status, conclusion, started in entries:
        completed = None
        if status == "completed" and started:
            completed = (
                datetime.fromisoformat(started.replace("Z", "+00:00"))
                + timedelta(seconds=10)
            ).isoformat()
        runs.append(
            dict(name=name, status=status, conclusion=conclusion,
                 started_at=started, completed_at=completed)
        )
    return runs


def _green_checks() -> list[dict]:
    return _timestamped(
        [(name, "completed", "success", EARLY) for name in REQUIRED_JOBS]
    )


def _snapshot(checks: list[dict]) -> dict:
    return {
        "total_count": len(checks),
        "check_runs": [
            dict(run, id=index, head_sha=FAKE_SHA)
            for index, run in enumerate(checks, 1)
        ],
    }


def _run_gate(tmp_path: Path, checks: list[dict]) -> subprocess.CompletedProcess[str]:
    return _run_snapshot(tmp_path, [_snapshot(checks)])


def test_release_gate_parses_and_quotes_the_tagged_sha() -> None:
    run = _extract_gate_body()
    assert 'git rev-list -n1 "$TAG"' in run
    assert "/commits/${SHA}/check-runs?filter=all&per_page=100" in run
    assert "gh api --paginate --slurp" in run
    assert 'python3 scripts/check_release_checks.py --sha "$SHA" "$CHECKS_JSON"' in run


def test_release_gate_passes_when_all_required_checks_are_green(tmp_path: Path) -> None:
    result = _run_gate(tmp_path, _green_checks())
    assert result.returncode == 0, result.stderr
    assert "all required checks succeeded" in result.stdout


@pytest.mark.parametrize("missing", REQUIRED_JOBS)
def test_release_gate_requires_each_exact_job(tmp_path: Path, missing: str) -> None:
    result = _run_gate(
        tmp_path, [run for run in _green_checks() if run["name"] != missing]
    )
    assert result.returncode != 0
    assert missing in result.stderr


@pytest.mark.parametrize(
    "conclusion",
    ["failure", "cancelled", "timed_out", "skipped", "neutral", "action_required", "stale"],
)
def test_release_gate_blocks_non_success(tmp_path: Path, conclusion: str) -> None:
    checks = _green_checks()
    checks[0]["conclusion"] = conclusion
    assert _run_gate(tmp_path, checks).returncode != 0


@pytest.mark.parametrize("name", REQUIRED_JOBS)
@pytest.mark.parametrize("reverse", [False, True])
def test_release_gate_stale_success_does_not_mask_newer_failure(
    tmp_path: Path, name: str, reverse: bool
) -> None:
    checks = _green_checks() + _timestamped([(name, "completed", "failure", LATE)])
    if reverse:
        checks.reverse()
    result = _run_gate(tmp_path, checks)
    assert result.returncode != 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", REQUIRED_JOBS)
def test_release_gate_newer_success_replaces_older_failure(
    tmp_path: Path, name: str
) -> None:
    checks = _timestamped([(name, "completed", "failure", EARLY)])
    checks += _timestamped(
        [(job, "completed", "success", LATE) for job in REQUIRED_JOBS]
    )
    result = _run_gate(tmp_path, checks)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "replacement",
    [
        "Backend  lint, types and tests",
        "Backend lint, types and tests extra",
        "prefix Backend lint, types and tests",
        "Backend lint, types and tests\n",
    ],
)
def test_release_gate_does_not_normalize_names(tmp_path: Path, replacement: str) -> None:
    checks = _green_checks()
    checks[0]["name"] = replacement
    assert _run_gate(tmp_path, checks).returncode != 0


@pytest.mark.parametrize("reverse", [False, True])
def test_release_gate_equal_start_failure_blocks_in_both_orders(
    tmp_path: Path, reverse: bool
) -> None:
    checks = _green_checks() + _timestamped(
        [(REQUIRED_JOBS[0], "completed", "failure", EARLY)]
    )
    if reverse:
        checks.reverse()
    assert _run_gate(tmp_path, checks).returncode != 0


@pytest.mark.parametrize("failure_end", [LATE, "2026-12-03T00:00:00Z"])
def test_release_gate_success_must_start_after_failure_ends(
    tmp_path: Path, failure_end: str
) -> None:
    checks = _timestamped([(REQUIRED_JOBS[0], "completed", "failure", EARLY)])
    checks[0]["completed_at"] = failure_end
    checks += _timestamped(
        [(name, "completed", "success", LATE) for name in REQUIRED_JOBS]
    )
    assert _run_gate(tmp_path, checks).returncode != 0


@pytest.mark.parametrize("status", ["queued", "in_progress", "pending", "waiting"])
def test_release_gate_unresolved_execution_blocks_even_with_success(
    tmp_path: Path, status: str
) -> None:
    checks = _green_checks() + _timestamped([(REQUIRED_JOBS[0], status, None, None)])
    result = _run_gate(tmp_path, checks)
    assert result.returncode != 0
    assert "unresolved" in result.stderr


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("started_at", None),
        ("started_at", "not-a-time"),
        ("started_at", "2026-12-01T00:00:00"),
        ("completed_at", None),
        ("completed_at", "2026-11-30T23:59:59Z"),
        ("conclusion", None),
    ],
)
def test_release_gate_missing_or_invalid_execution_data_blocks(
    tmp_path: Path, field: str, value: object
) -> None:
    checks = _green_checks()
    checks[0][field] = value
    assert _run_gate(tmp_path, checks).returncode != 0


def test_release_gate_compares_timestamp_offsets_as_time(tmp_path: Path) -> None:
    checks = _timestamped(
        [(REQUIRED_JOBS[0], "completed", "failure", "2026-12-01T01:00:00+01:00")]
    )
    checks += _timestamped(
        [(name, "completed", "success", "2026-12-01T00:01:00Z") for name in REQUIRED_JOBS]
    )
    result = _run_gate(tmp_path, checks)
    assert result.returncode == 0, result.stderr


def test_release_gate_ignores_unrelated_unfinished_checks(tmp_path: Path) -> None:
    checks = _green_checks() + _timestamped([("Release image", "in_progress", None, None)])
    assert _run_gate(tmp_path, checks).returncode == 0


def test_release_gate_reads_required_checks_beyond_first_page(tmp_path: Path) -> None:
    checks = _timestamped(
        [(f"unrelated {index}", "completed", "success", EARLY) for index in range(100)]
    ) + _green_checks()
    snapshot = _snapshot(checks)
    pages = [
        dict(total_count=106, check_runs=snapshot["check_runs"][:100]),
        dict(total_count=106, check_runs=snapshot["check_runs"][100:]),
    ]
    result = _run_snapshot(tmp_path, pages)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("fault", ["missing_page", "duplicate", "wrong_sha", "count_changed"])
def test_release_gate_rejects_incomplete_or_inconsistent_snapshots(
    tmp_path: Path, fault: str
) -> None:
    snapshot = _snapshot(_green_checks())
    pages = [snapshot]
    if fault == "missing_page":
        snapshot["total_count"] += 1
    elif fault == "duplicate":
        snapshot["check_runs"][1]["id"] = snapshot["check_runs"][0]["id"]
    elif fault == "wrong_sha":
        snapshot["check_runs"][0]["head_sha"] = "a" * 40
    else:
        pages.append(dict(total_count=7, check_runs=[]))
    assert _run_snapshot(tmp_path, pages).returncode != 0


@pytest.mark.parametrize("payload", ["invalid-json", {}, [], {"total_count": 6}])
def test_release_gate_rejects_malformed_api_payload(tmp_path: Path, payload: object) -> None:
    assert _run_snapshot(tmp_path, payload).returncode != 0


def test_release_gate_api_failure_cannot_publish_partial_success(tmp_path: Path) -> None:
    result = _run_snapshot(tmp_path, [_snapshot(_green_checks())], gh_exit=1)
    assert result.returncode != 0
    assert "all required checks succeeded" not in result.stdout


def test_image_workflow_builds_both_architectures_without_pushing() -> None:
    workflow = (WORKFLOWS / "image.yml").read_text(encoding="utf-8")
    assert "linux/amd64" in workflow
    assert "linux/arm64" in workflow
    assert "ubuntu-24.04-arm" in workflow
    assert "push: false" in workflow
    assert "push: true" not in workflow
    assert "docker/login-action" not in workflow
    assert "scripts/lite_smoke.sh" in workflow
    assert "password" not in workflow.lower()


def test_release_workflow_publishes_multi_arch_image_to_project_ghcr() -> None:
    workflow = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert "types: [published]" in workflow
    assert "packages: write" in workflow
    assert "contents: read" in workflow
    assert "checks: read" in workflow
    assert "file: ./Dockerfile" in workflow
    assert "steps.image.outputs.digest" in workflow
    assert "GITHUB_STEP_SUMMARY" in workflow
    assert "linux/amd64,linux/arm64" in workflow
    assert "push: true" in workflow
    assert "ghcr.io/sipyourdrink-ltd/hireex-oss" in workflow
    assert "github.event.release.tag_name" in workflow
    assert re.search(
        r"(?m)^\s*- uses: docker/login-action@[0-9a-f]{40}\s+# v3(?:\.\d+)*$", workflow
    )


def test_release_workflow_validates_tag_and_requires_green_checks_on_tagged_sha() -> None:
    workflow = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    # M1: tag validated as a Docker tag before build.
    assert "A-Za-z0-9_][A-Za-z0-9._-]" in workflow or "A-Za-z0-9._-" in workflow
    # I1: exact SHA resolution + check-runs gate with all required jobs.
    assert "git rev-list -n1" in workflow
    assert "check-runs" in workflow
    assert "GITHUB_TOKEN" in workflow
    for job in (
        "Backend lint, types and tests",
        "Migrations on fresh PostgreSQL 17",
        "Frontend lint, types, tests and static export",
        "Clean-room provenance scanner and shell syntax",
        "Build and smoke (amd64)",
        "Build and smoke (arm64)",
    ):
        assert job in (PROJECT_ROOT / "scripts/check_release_checks.py").read_text(), job
    # Gate runs before login/build so a failure cannot publish.
    login_pos = workflow.index("docker/login-action")
    build_pos = workflow.index("docker/build-push-action")
    gate_pos = workflow.index("git rev-list -n1")
    assert gate_pos < login_pos
    assert gate_pos < build_pos
    tag_pos = workflow.index("A-Za-z0-9._-")
    assert tag_pos < build_pos


def test_installer_defaults_to_the_project_ghcr_image() -> None:
    installer = INSTALLER.read_text(encoding="utf-8")
    assert "IMAGE=${HIREEX_IMAGE:-ghcr.io/sipyourdrink-ltd/hireex-oss}" in installer


def test_ci_workflow_runs_lint_types_tests_and_the_scanner() -> None:
    workflow = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    for command in (
        "uv run ruff check",
        "uv run mypy app domain",
        "uv run --frozen pytest -q",
        "pnpm lint",
        "pnpm typecheck",
        "pnpm test",
        "pnpm build:static",
        "scripts/check_clean_room.py",
        "sh -n install.sh",
        "sh -n scripts/lite_smoke.sh",
        "sh -n deploy/lite/entrypoint.sh",
    ):
        assert command in workflow, command
    assert "get_heads" in workflow


def test_shell_scripts_are_posix_syntax() -> None:
    for script in (
        INSTALLER,
        PROJECT_ROOT / "scripts" / "lite_smoke.sh",
        PROJECT_ROOT / "deploy" / "lite" / "entrypoint.sh",
    ):
        completed = subprocess.run(
            ["sh", "-n", str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, f"{script}: {completed.stderr}"
