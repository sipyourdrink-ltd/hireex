"""Thin pytest launcher with an ``--e2e`` guard.

Exists to keep the e2e invariant visible at the CLI: running the
end-to-end suite without an isolated disposable database is the exact
failure mode that leaked agent rows into the operator's live
``job_listings`` table. This launcher enforces the guard before
delegating to pytest so a mis-configured run fails with a clear error
instead of silently writing to prod.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

_REPO_ROOT: Path = Path(__file__).resolve().parents[1]
_E2E_DIR: Path = _REPO_ROOT / "tests" / "e2e"
_UNIT_DIR: Path = _REPO_ROOT / "tests" / "unit"
_INTEGRATION_DIR: Path = _REPO_ROOT / "tests" / "integration"


def _parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    """Parse launcher args; forward the remainder to pytest verbatim."""
    parser = argparse.ArgumentParser(
        description=(
            "HireEx test launcher. Selects a suite subset and forwards "
            "any trailing flags to pytest."
        ),
        allow_abbrev=False,
    )
    parser.add_argument(
        "--e2e",
        action="store_true",
        help=(
            "Run the end-to-end suite (tests/e2e). REQUIRES a disposable "
            "database; see the docstring on the ``e2e`` marker in "
            "pyproject.toml."
        ),
    )
    parser.add_argument(
        "--unit",
        action="store_true",
        help="Run only unit tests (tests/unit).",
    )
    parser.add_argument(
        "--integration",
        action="store_true",
        help="Run only integration tests (tests/integration).",
    )
    return parser.parse_known_args(argv)


def _e2e_guard() -> None:
    """Abort with a clear error when the e2e suite lacks a safe DB URL.

    The disposable-DB fixture needs an admin URL it can use to CREATE /
    DROP a ``hireex_e2e_<uuid8>`` database. Accept either
    ``HIREEX_DB_ADMIN_URL`` (explicit) or the compose-default credentials
    derived from ``POSTGRES_PASSWORD`` + ``HIREEX_DB_HOST``. Reject any
    value of ``HIREEX_E2E_DB_URL`` that does not embed a ``_e2e`` /
    ``_test`` marker.
    """
    preset = os.environ.get("HIREEX_E2E_DB_URL")
    if preset:
        db_name = preset.rsplit("/", 1)[-1].split("?", 1)[0]
        if not any(sfx in db_name for sfx in ("_e2e", "_test")):
            sys.stderr.write(
                f"[run_tests] HIREEX_E2E_DB_URL={preset!r} is not an "
                "isolated disposable database (expected a _e2e / _test "
                "suffix). Refusing to run — this is the guard that "
                "prevents leaking rows into the live job_listings table.\n",
            )
            sys.exit(1)
        return

    admin = os.environ.get("HIREEX_DB_ADMIN_URL")
    pwd = os.environ.get("POSTGRES_PASSWORD")
    if not admin and not pwd:
        sys.stderr.write(
            "[run_tests] e2e suite needs an isolated DB. Set either:\n"
            "  - HIREEX_DB_ADMIN_URL=postgresql://postgres:<pw>@db:5432/postgres\n"
            "    (suite will CREATE hireex_e2e_<uuid8>, migrate, DROP at end)\n"
            "  - HIREEX_E2E_DB_URL=postgresql+asyncpg://.../hireex_e2e_local\n"
            "    (suite will use the pre-created DB; still must end _e2e / _test)\n"
            "  - POSTGRES_PASSWORD=<compose default password>\n"
            "    (suite will build the admin URL from the compose default)\n",
        )
        sys.exit(1)


def _run_pytest(paths: list[Path], extra: list[str]) -> int:
    """Invoke pytest via ``uv run`` on ``paths`` + pass-through flags."""
    cmd = ["uv", "run", "pytest", *[str(p) for p in paths], *extra]
    sys.stdout.write(f"[run_tests] {' '.join(cmd)}\n")
    sys.stdout.flush()
    return subprocess.run(  # noqa: S603 — argv is composed from repo-local paths.
        cmd,
        cwd=_REPO_ROOT,
        check=False,
    ).returncode


def main(argv: list[str] | None = None) -> int:
    """Dispatch to the requested suite; default: unit + integration."""
    if argv is None:
        argv = sys.argv[1:]
    opts, extra = _parse_args(argv)

    if opts.e2e:
        _e2e_guard()
        return _run_pytest([_E2E_DIR], extra)

    selected: list[Path] = []
    if opts.unit:
        selected.append(_UNIT_DIR)
    if opts.integration:
        selected.append(_INTEGRATION_DIR)
    if not selected:
        # Default: unit + integration only; never touches e2e implicitly.
        selected = [_UNIT_DIR, _INTEGRATION_DIR]
    return _run_pytest(selected, extra)


if __name__ == "__main__":
    raise SystemExit(main())
