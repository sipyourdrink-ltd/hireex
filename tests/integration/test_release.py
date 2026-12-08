"""Release contract: installer negatives/positives and CI workflow guarantees.

These tests use synthetic `docker` and `curl` stubs, so they run without a Docker
engine. They exercise the real `install.sh` control flow: platform and checksum
refusal, no overwrite of an existing container or volume, and a health/static
check before success. Workflow assertions prove the image workflow builds both
architectures without pushing.
"""

from __future__ import annotations

import os
import subprocess
import textwrap
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
INSTALLER = PROJECT_ROOT / "install.sh"
WORKFLOWS = PROJECT_ROOT / ".github" / "workflows"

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
                *RepoDigests*) echo "hireex/hireex@sha256:deadbeef" ;;
            esac
            exit 0
            ;;
        run)
            [ -e "$state/run_fails" ] && exit 1
            echo "container-id"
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
    assert "docker rm -f hireex" in calls
    assert "docker volume rm hireex-lite-data" in calls


def test_installer_success_prints_the_ready_url_for_the_selected_platform(
    stub_environment: tuple[dict[str, str], Path],
) -> None:
    environment, state = stub_environment
    environment["HIREEX_PLATFORM"] = "arm64"
    result = _install(environment)
    assert result.returncode == 0, result.stderr
    assert "Open http://localhost:8080" in result.stdout
    calls = _calls(state)
    assert "docker pull --platform linux/arm64" in calls
    assert "docker volume create hireex-lite-data" in calls
    assert "-p 127.0.0.1:8080:8080" in calls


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
