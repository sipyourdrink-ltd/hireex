"""Unit tests for ``scripts/sync_local_to_prod.sh``.

The orchestrator wraps ``pg_dump``, ``scp``, and an SSH-driven remote
restore. We do **not** want any of those to fire during the test suite,
so every test runs the script with ``--dry-run`` (which downgrades
every command to an ``echo``) and asserts on the captured stdout/stderr.

What we cover:

* The script's bash syntax parses (``bash -n``).
* ``--dry-run`` echoes every Phase 1 step and the remote heredoc, but
  invokes neither ``docker``, nor ``scp``, nor ``ssh``.
* Each ``--skip-*`` toggle suppresses the matching step.
* The script aborts when ``HIREEX_DATABASE__URL`` is unset and no
  ``.env`` file exists in the repo root.
* The orchestrator points the score backfill at
  ``user@example.com`` (the operator-user identity that owns the
  6,589 backfilled rows per MT-20 §2).
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "sync_local_to_prod.sh"
_BASH = shutil.which("bash")


pytestmark = pytest.mark.skipif(
    _BASH is None,
    reason="bash not available on PATH",
)


def _run(
    *args: str,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the sync orchestrator with the given args, capture all output."""
    full_env = {**os.environ, **(env or {})}
    assert _BASH is not None  # narrowed by pytestmark
    return subprocess.run(  # noqa: S603 — test-controlled argv
        [_BASH, str(_SCRIPT), *args],
        env=full_env,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_script_parses() -> None:
    """``bash -n`` accepts the script."""
    assert _BASH is not None
    res = subprocess.run(  # noqa: S603 — test-only
        [_BASH, "-n", str(_SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_help_exits_zero() -> None:
    """``--help`` is a no-op exit 0."""
    res = _run("--help")
    assert res.returncode == 0
    assert "Usage:" in res.stdout
    assert "--dry-run" in res.stdout


def test_unknown_arg_exits_two() -> None:
    res = _run("--definitely-not-a-real-flag")
    assert res.returncode == 2


def test_requires_db_url(tmp_path: Path) -> None:
    """Without DSN and without ``.env`` the script aborts."""
    # Use a clean temp dir as the script's cwd so the .env probe misses.
    repo_stub = tmp_path / "repo"
    (repo_stub / "scripts").mkdir(parents=True)
    shutil.copy(_SCRIPT, repo_stub / "scripts" / "sync_local_to_prod.sh")

    env = {k: v for k, v in os.environ.items() if k != "HIREEX_DATABASE__URL"}
    env.pop("HIREEX_DATABASE__URL", None)

    assert _BASH is not None
    res = subprocess.run(  # noqa: S603 — test-only
        [_BASH, str(repo_stub / "scripts" / "sync_local_to_prod.sh"), "--dry-run"],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert res.returncode == 1
    assert "HIREEX_DATABASE__URL" in res.stderr


def test_dry_run_does_not_invoke_docker(tmp_path: Path) -> None:
    """``--dry-run`` should not attempt docker, scp, or ssh.

    We sandbox PATH to a directory that contains *only* a no-op
    ``docker`` / ``scp`` / ``ssh`` shim that fails loudly. If the
    script invoked any of them we would see ``DRYRUN_VIOLATION`` in
    the output. Bash itself is provided through a symlink so the
    parent ``bash -c`` invocation still works.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    real_bash = shutil.which("bash") or "/bin/bash"
    real_gzip = shutil.which("gzip") or "/usr/bin/gzip"
    real_mkdir = shutil.which("mkdir") or "/bin/mkdir"
    real_seq = shutil.which("seq") or "/usr/bin/seq"
    real_dirname = shutil.which("dirname") or "/usr/bin/dirname"
    real_date = shutil.which("date") or "/bin/date"
    real_sed = shutil.which("sed") or "/usr/bin/sed"
    real_cat = shutil.which("cat") or "/bin/cat"
    for name, target in (
        ("bash", real_bash),
        ("gzip", real_gzip),
        ("mkdir", real_mkdir),
        ("seq", real_seq),
        ("dirname", real_dirname),
        ("date", real_date),
        ("sed", real_sed),
        ("cat", real_cat),
    ):
        (bin_dir / name).symlink_to(target)
    for forbidden in ("docker", "scp", "ssh"):
        shim = bin_dir / forbidden
        shim.write_text(
            f"#!/usr/bin/env bash\necho DRYRUN_VIOLATION_{forbidden} >&2\nexit 99\n",
        )
        shim.chmod(0o755)

    env = {
        "HIREEX_DATABASE__URL": "postgresql://x:y@localhost/test",
        "PATH": str(bin_dir),
    }
    res = _run("--dry-run", "--skip-ship", env=env)
    output = res.stdout + res.stderr
    assert res.returncode == 0, (
        f"dry-run failed unexpectedly:\nstdout={res.stdout}\nstderr={res.stderr}"
    )
    assert "DRYRUN_VIOLATION_docker" not in output
    assert "DRYRUN_VIOLATION_scp" not in output
    assert "DRYRUN_VIOLATION_ssh" not in output


def test_dry_run_emits_phase_markers() -> None:
    env = {"HIREEX_DATABASE__URL": "postgresql://x:y@localhost/test"}
    res = _run("--dry-run", env=env)
    assert res.returncode == 0
    output = res.stdout + res.stderr
    for marker in (
        "Phase 1 step 1",
        "Phase 1 step 2",
        "Phase 1 step 3",
        "Phase 1 step 4",
        "Phase 2",
    ):
        assert marker in output, f"missing phase marker: {marker}\n{output}"


def test_dry_run_targets_operator_user_email_for_backfill() -> None:
    env = {"HIREEX_DATABASE__URL": "postgresql://x:y@localhost/test"}
    res = _run("--dry-run", env=env)
    assert res.returncode == 0
    output = res.stdout + res.stderr
    assert "scripts.backfill_legacy_scores_to_job_scores" in output
    assert '--user-email "user@example.com"' in output
    assert "scripts.seed_initial_users" in output


def test_skip_ship_suppresses_scp_step() -> None:
    env = {"HIREEX_DATABASE__URL": "postgresql://x:y@localhost/test"}
    res = _run("--dry-run", "--skip-ship", env=env)
    assert res.returncode == 0
    output = res.stdout + res.stderr
    assert "step 4 — skipped (--skip-ship)" in output
    assert "+ scp " not in output


def test_skip_freeze_suppresses_compose_stop() -> None:
    env = {"HIREEX_DATABASE__URL": "postgresql://x:y@localhost/test"}
    res = _run("--dry-run", "--skip-freeze", env=env)
    assert res.returncode == 0
    output = res.stdout + res.stderr
    assert "step 1 — skipped (--skip-freeze)" in output
    assert "step 3 — skipped (--skip-freeze)" in output
    assert "docker compose -f" not in output or "stop api" not in output


def test_skip_seed_suppresses_remote_seed_block() -> None:
    env = {"HIREEX_DATABASE__URL": "postgresql://x:y@localhost/test"}
    res = _run("--dry-run", "--skip-seed", env=env)
    assert res.returncode == 0
    output = res.stdout + res.stderr
    # In skip-seed mode, the rendered remote heredoc still contains
    # the seed block but it is gated behind ``if [[ 1 -eq 0 ]]``.
    assert 'if [[ "1" -eq 0 ]]; then' in output


def test_dump_name_override_propagates() -> None:
    env = {"HIREEX_DATABASE__URL": "postgresql://x:y@localhost/test"}
    res = _run("--dry-run", "--dump-name", "custom-snap.sql", env=env)
    assert res.returncode == 0
    assert "custom-snap.sql" in (res.stdout + res.stderr)
