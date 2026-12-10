"""Validate, install, connect and remove the plugin in an isolated Claude home.

This does not sign in, perform model inference, or call job tools. Full
authenticated client tool-use remains a separate owner compatibility check.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugins/hireex"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--claude", type=Path, required=True)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    binary = args.claude.expanduser().resolve(strict=True)
    steps: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="hireex-claude-check-") as temporary:
        home = Path(temporary) / "home"
        home.mkdir()
        marketplace = Path(temporary) / "private-marketplace"
        shutil.copytree(
            PLUGIN, marketplace / "hireex",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        catalog_dir = marketplace / ".claude-plugin"
        catalog_dir.mkdir()
        (catalog_dir / "marketplace.json").write_text(json.dumps({
            "name": "hireex-private-smoke",
            "owner": {"name": "Hireex private compatibility check"},
            "plugins": [{"name": "hireex", "source": "./hireex"}],
        }))
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "LANG": "C.UTF-8",
            "HIREEX_APP_ROOT": str(ROOT),
            "HIREEX_DATA_DIR": str(home / "synthetic-users"),
            # MCP connection uses initialize/tools/list, never an existing database.
            "HIREEX_DATABASE_URL":
                "postgresql+asyncpg://synthetic@127.0.0.1:1/hireex_plugin_test",
        }

        def run(name: str, arguments: list[str]) -> subprocess.CompletedProcess[str]:
            result = subprocess.run(
                [str(binary), *arguments], cwd=home, env=env,
                capture_output=True, text=True, timeout=60,
            )
            output = result.stdout + result.stderr
            print(name + ": exit " + str(result.returncode), flush=True)
            print(output, end="" if output.endswith("\n") else "\n", flush=True)
            steps.append({"name": name, "exit_code": result.returncode, "output": output})
            return result

        version = run("version", ["--version"]).stdout.strip()
        validate = run("manifest", ["plugin", "validate", str(marketplace / "hireex")])
        if validate.returncode:
            return validate.returncode
        added = run("marketplace_add", ["plugin", "marketplace", "add", str(marketplace)])
        if added.returncode:
            return added.returncode
        installed = run(
            "install", ["plugin", "install", "hireex@hireex-private-smoke", "--scope", "user"]
        )
        if installed.returncode:
            return installed.returncode
        listing = run("installed_list", ["plugin", "list", "--json"])
        records = json.loads(listing.stdout)
        if not any(
            item.get("id") == "hireex@hireex-private-smoke" and item.get("enabled")
            for item in records
        ):
            raise RuntimeError("The installed plugin is absent or disabled.")
        connected = run("mcp_connection", ["mcp", "list"])
        connection_text = connected.stdout + connected.stderr
        connection_ok = (
            connected.returncode == 0
            and "hireex" in connection_text.lower()
            and "connected" in connection_text.lower()
            and "failed" not in connection_text.lower()
        )
        run("uninstall", ["plugin", "uninstall", "hireex@hireex-private-smoke", "--scope", "user"])
        run("marketplace_remove", ["plugin", "marketplace", "remove", "hireex-private-smoke"])
        remaining = run("remaining_plugins", ["plugin", "list", "--json"])
        removed = not any(
            item.get("id") == "hireex@hireex-private-smoke"
            for item in json.loads(remaining.stdout)
        )
        receipt = {
            "checked_at": datetime.now(UTC).isoformat(),
            "client": version,
            "isolation": "temporary HOME, private temporary marketplace, no provider credentials",
            "manifest": "PASS",
            "install": "PASS",
            "mcp_connection": "PASS" if connection_ok else "UNVERIFIED",
            "uninstall": "PASS" if removed else "FAIL",
            "authenticated_tool_use": "UNVERIFIED",
            "model_inference": "NOT_RUN",
            "steps": steps,
        }
        if args.receipt:
            args.receipt.parent.mkdir(parents=True, exist_ok=True)
            args.receipt.write_text(json.dumps(receipt, indent=2) + "\n")
        return 0 if connection_ok and removed and all(s["exit_code"] == 0 for s in steps) else 1


if __name__ == "__main__":
    raise SystemExit(main())
