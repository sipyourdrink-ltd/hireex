"""MT-218 — dev docker-compose.yml must bind every published port to 127.0.0.1.

Mis-deploying this file to a public host MUST NOT expose db/redis/api/web
to the internet. The guard is the ``127.0.0.1:`` prefix on every ``ports``
mapping; this test pins it.
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV_COMPOSE = REPO_ROOT / "docker-compose.yml"


def test_every_published_port_is_loopback_only() -> None:
    """Every ``ports:`` entry in the dev compose must start with 127.0.0.1."""
    raw = yaml.safe_load(DEV_COMPOSE.read_text())
    services = raw.get("services") or {}
    offenders: list[str] = []
    for name, body in services.items():
        for mapping in body.get("ports") or []:
            spec = mapping if isinstance(mapping, str) else str(mapping)
            if not spec.startswith("127.0.0.1:"):
                offenders.append(f"{name}: {spec}")
    assert not offenders, (
        "Dev compose publishes non-loopback ports — risk of internet "
        "exposure on a mis-deployed VPS:\n  " + "\n  ".join(offenders)
    )
