"""Locate the operator-selected source installation, even from a cached plugin.

No install, shell evaluation, downloads, credentials or database writes occur
here. The application's Python environment owns all runtime dependencies.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def fail(message: str) -> int:
    print("Hireex MCP: " + message, file=sys.stderr)
    return 2


def main() -> int:
    if sys.argv[1:] not in ([], ["--serve"]):
        return fail("this launcher accepts no user arguments.")
    raw_root = os.environ.get("HIREEX_APP_ROOT", "")
    if not raw_root or not Path(raw_root).is_absolute():
        return fail("set HIREEX_APP_ROOT to the absolute path of your Hireex checkout.")
    root = Path(raw_root).resolve()
    required = ("pyproject.toml", "app/config.py", "mcp/server.py", "mcp/tools.py")
    if not all((root / name).is_file() for name in required):
        return fail("HIREEX_APP_ROOT is not a complete current Hireex checkout.")
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        return fail("application environment is missing; run uv sync --frozen in the checkout.")
    if not sys.argv[1:]:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(root)
        env["PYTHONUNBUFFERED"] = "1"
        os.chdir(root)
        try:
            os.execve(
                str(python),
                [str(python), "-u", str(Path(__file__).resolve()), "--serve"],
                env,
            )
        except OSError:
            return fail("cannot start the application's Python; check the checkout environment.")
    if sys.version_info < (3, 12):  # noqa: UP036 - stdlib bootstrap may use older Python
        return fail("the application requires Python 3.12 or later; recreate its uv environment.")
    sys.path.insert(0, str(root))
    try:
        from mcp import server
    except ImportError:
        return fail(
            "application dependencies are missing or incompatible; "
            "run uv sync --frozen in the selected checkout."
        )
    if Path(server.__file__).resolve() != (root / "mcp/server.py").resolve():
        return fail("another mcp package shadows Hireex; use the checkout's clean uv environment.")
    return server.main([])


if __name__ == "__main__":
    raise SystemExit(main())
