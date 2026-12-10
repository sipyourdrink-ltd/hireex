"""Run the private plugin checks against one disposable PostgreSQL container.

The database password exists only in process memory/child environments. Test
output is scrubbed before printing. No app .env, provider key, real profile,
production database or mounted volume is used. Existing repository service
guards remain enabled.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import secrets
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17-bookworm"
DATABASE = "hireex_plugin_test"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    if (ROOT / ".env").exists():
        raise SystemExit("Refusing a checkout with .env; use a clean isolated worktree.")
    name = "hireex-hx02-test-" + uuid4().hex[:12]
    password = secrets.token_hex(24)
    docker_env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
    docker_env["POSTGRES_PASSWORD"] = password

    def docker(*values: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["docker", *values], env=docker_env, capture_output=True, text=True, timeout=300
        )

    if docker("image", "inspect", IMAGE).returncode != 0:
        print("Pulling the disposable PostgreSQL test image.", flush=True)
        if docker("pull", IMAGE).returncode != 0:
            raise SystemExit("Cannot obtain the PostgreSQL test image.")
    created = docker(
        "run", "-d", "--rm", "--name", name,
        "--label", "hireex.test=pro-hx02",
        "--env", "POSTGRES_PASSWORD", "--env", "POSTGRES_DB=" + DATABASE,
        "--tmpfs", "/var/lib/postgresql/data:rw",
        "-p", "127.0.0.1::5432", IMAGE,
    )
    if created.returncode != 0:
        raise SystemExit("Cannot start the isolated PostgreSQL test container.")
    print("Disposable PostgreSQL started: " + name, flush=True)
    checks: list[dict[str, object]] = []
    try:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            ready = docker("exec", name, "pg_isready", "-h", "127.0.0.1",
                           "-U", "postgres", "-d", DATABASE)
            if ready.returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("Disposable PostgreSQL did not become ready.")
        mapped = docker("port", name, "5432/tcp").stdout.strip()
        if not mapped.startswith("127.0.0.1:") or len(mapped.splitlines()) != 1:
            raise RuntimeError("Test database is not mapped only to loopback.")
        port = int(mapped.rsplit(":", 1)[1])
        if port == 5432:
            raise RuntimeError("Refusing default PostgreSQL port.")
        database_url = f"postgresql+asyncpg://postgres:{password}@127.0.0.1:{port}/{DATABASE}"
        with tempfile.TemporaryDirectory(prefix="hireex-hx02-check-") as temporary:
            env = {
                "PATH": os.environ["PATH"],
                "HOME": temporary,
                "LANG": "C.UTF-8",
                "HIREEX_TEST_DATABASE_URL": database_url,
                "HIREEX_TEST_ALLOW_DESTRUCTIVE": "1",
                "HIREEX_DATABASE__URL": database_url,
                "HIREEX_DATABASE_URL": database_url,
                "HIREEX_DATA_DIR": str(Path(temporary) / "users"),
                "REDIS_URL": "redis://127.0.0.1:1/0",
                "HIREEX_REDIS__URL": "redis://127.0.0.1:1/0",
            }
            commands = [
                ("ruff", [
                    str(ROOT / ".venv/bin/ruff"), "check",
                    "mcp/server.py", "mcp/tools.py", "tests/test_mcp.py", "plugins/hireex",
                ]),
                ("pytest", [
                    str(ROOT / ".venv/bin/python"), "-m", "pytest", "-q",
                    "--disable-warnings", "--tb=short", "tests/test_mcp.py",
                    "plugins/hireex/tests/test_plugin.py",
                ]),
            ]
            for label, command in commands:
                print("Running " + label, flush=True)
                completed = subprocess.run(
                    command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, timeout=600,
                )
                output = completed.stdout.replace(database_url, "<test-database-url>")
                output = output.replace(password, "<test-password>")
                print(output, end="" if output.endswith("\n") else "\n", flush=True)
                checks.append({"name": label, "exit_code": completed.returncode, "output": output})
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--short"], cwd=ROOT, text=True)
        receipt = {
            "package": "GP-02 / H01.1",
            "checked_at": datetime.now(UTC).isoformat(),
            "head_sha": sha,
            "worktree_dirty": bool(dirty),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "postgres_image": IMAGE,
            "checks": checks,
            "claude_client": "UNVERIFIED",
            "live_sources": "NOT_RUN",
            "model_inference": "NOT_RUN",
            "database": "disposable container; no mounted volumes",
        }
        if args.receipt:
            args.receipt.parent.mkdir(parents=True, exist_ok=True)
            args.receipt.write_text(json.dumps(receipt, indent=2) + "\n")
        print("CHECK_RESULT " + ("PASS" if all(c["exit_code"] == 0 for c in checks) else "FAIL"))
        return 0 if all(c["exit_code"] == 0 for c in checks) else 1
    finally:
        removed = docker("rm", "-f", name)
        if removed.returncode != 0:
            print("Cleanup failed for disposable container " + name, file=sys.stderr)
        else:
            print("Disposable PostgreSQL removed: " + name, flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
