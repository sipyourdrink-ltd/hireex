"""Lite image contract and optional live image test.

The contract tests read the actual Dockerfile, entrypoint, and compose file and
assert the properties the release depends on. The live test runs only when
``HIREEX_LITE_IMAGE`` names a built image and the Docker engine is reachable;
it boots a fresh volume and performs the same readiness, static, API and refusal
checks as ``scripts/lite_smoke.sh``.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = PROJECT_ROOT / "Dockerfile"
ENTRYPOINT = PROJECT_ROOT / "deploy" / "lite" / "entrypoint.sh"
COMPOSE = PROJECT_ROOT / "compose.lite.yml"
SMOKE = PROJECT_ROOT / "scripts" / "lite_smoke.sh"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_dockerfile_builds_from_locked_inputs_and_pins_postgres_17() -> None:
    dockerfile = _text(DOCKERFILE)
    assert dockerfile.count("\nFROM ") >= 2
    assert "pnpm install --frozen-lockfile" in dockerfile
    assert "pnpm build:static" in dockerfile
    assert "COPY web/public ./public" in dockerfile
    assert "uv sync --frozen --no-dev" in dockerfile
    assert "postgresql-17" in dockerfile
    assert "postgresql-17-pgvector" in dockerfile
    assert "redis-server" in dockerfile
    assert 'VOLUME ["/data"]' in dockerfile
    assert "EXPOSE 8080" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "/api/healthz" in dockerfile
    assert "COPY deploy/lite/entrypoint.sh /usr/local/bin/hireex-entrypoint" in dockerfile
    assert "COPY . ." not in dockerfile


def test_image_carries_the_license_and_notices() -> None:
    dockerfile = _text(DOCKERFILE)
    assert "COPY LICENSE NOTICE THIRD_PARTY_NOTICES.md ./" in dockerfile
    ignored = _text(PROJECT_ROOT / ".dockerignore").split()
    for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"):
        assert (PROJECT_ROOT / name).is_file(), name
        assert name not in ignored, name
    notices = _text(PROJECT_ROOT / "THIRD_PARTY_NOTICES.md")
    assert "The terms for this software itself are in `LICENSE`." in notices


def test_entrypoint_is_non_root_runtime_without_secret_echo() -> None:
    entrypoint = _text(ENTRYPOINT)
    assert entrypoint.startswith("#!/bin/sh\n")
    assert "set -eu" in entrypoint
    assert "set -x" not in entrypoint
    assert "gosu hireex /app/.venv/bin/python" in entrypoint
    assert "Open http://localhost:$PORT" in entrypoint
    assert "HIREEX_READY_TIMEOUT" in entrypoint
    assert 'ALLOW_REMOTE" = "true"' in entrypoint
    assert "remote access requires authenticated mode" in entrypoint
    # Secrets are read from files and never passed to printf/log.
    for line in entrypoint.splitlines():
        lowered = line.strip().lower()
        if lowered.startswith(("log ", "printf ")):
            for secret in ("db_password", "redis_password", "jwt_secret"):
                assert secret not in lowered, line


def test_compose_publishes_only_loopback_with_a_named_volume() -> None:
    compose = _text(COMPOSE)
    assert '"127.0.0.1:8080:8080"' in compose
    assert "hireex-lite-data:/data" in compose
    assert "name: hireex-lite-data" in compose
    assert "/api/healthz" in compose
    assert "password" not in compose.lower()
    assert "hireex_jwt" not in compose.lower()
    assert "hireex_database_url" not in compose.lower()


def _docker(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def _docker_available() -> bool:
    return _docker("info").returncode == 0


@pytest.mark.skipif(
    not os.environ.get("HIREEX_LITE_IMAGE"),
    reason="set HIREEX_LITE_IMAGE to a built image to run the live image test",
)
def test_fresh_image_boot_assets_and_refusal() -> None:
    image = os.environ["HIREEX_LITE_IMAGE"]
    if not _docker_available():
        pytest.skip("Docker engine is not reachable")
    token = uuid.uuid4().hex[:10]
    name = f"hireex-test-{token}"
    volume = f"hireex-test-{token}"

    try:
        started = _docker(
            "run",
            "-d",
            "--name",
            name,
            "-p",
            "127.0.0.1::8080",
            "-v",
            f"{volume}:/data",
            "-e",
            "HIREEX_PORT=8080",
            image,
        )
        assert started.returncode == 0, started.stderr

        mapping = _docker("port", name, "8080/tcp").stdout.strip().splitlines()[0]
        port = mapping.rsplit(":", 1)[1]

        deadline = time.monotonic() + 240
        ready = None
        while time.monotonic() < deadline:
            health = subprocess.run(
                ["curl", "-sS", "-o", "-", "-w", "\n%{http_code}",
                 f"http://127.0.0.1:{port}/api/healthz"],
                capture_output=True,
                text=True,
                check=False,
            )
            if health.returncode == 0 and health.stdout.strip().endswith("200"):
                payload = json.loads(health.stdout.rsplit("\n", 1)[0])
                if payload.get("ready") is True:
                    ready = payload
                    break
            time.sleep(2)
        assert ready is not None, _docker("logs", "--tail", "80", name).stdout

        index = subprocess.run(
            ["curl", "-fsS", f"http://127.0.0.1:{port}/"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert index.returncode == 0
        assert "Hireex" in index.stdout

        setup = subprocess.run(
            ["curl", "-fsS", f"http://127.0.0.1:{port}/api/setup/status"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert setup.returncode == 0
        assert "first_run" in json.loads(setup.stdout)

        logs = _docker("logs", name).stdout + _docker("logs", name).stderr
        assert "postgresql+asyncpg://hireex:" not in logs

        refusal = _docker(
            "run",
            "--rm",
            "-e",
            "HIREEX_ALLOW_REMOTE=true",
            "-e",
            "HIREEX_LOCAL_SINGLE_USER=true",
            image,
        )
        assert refusal.returncode != 0
        assert "remote access requires authenticated mode" in refusal.stdout + refusal.stderr
    finally:
        _docker("rm", "-f", name)
        _docker("volume", "rm", volume)
