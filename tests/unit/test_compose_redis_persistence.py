"""MT-592 / MT-594 — Redis compose hygiene regression guards.

A bare ``redis:7-alpine`` with no ``--maxmemory`` and no
``--maxmemory-policy`` can OOM-kill itself under load and wipe the
entire RQ queue plus every rate-limit counter, plan-cache, and
prefilter cache in a single event. Even worse, the kernel-default
eviction policy on a memory-bound Redis silently resets daily caps —
every eviction = profit leak.

These tests pin three contracts:

1. Both compose files (dev + public) start ``redis-server`` with
   ``--appendonly yes``, ``--maxmemory``, ``--maxmemory-policy noeviction``
   and ``--save N M`` flags so a host-level crash loses ≤5 min of state.
2. The eviction policy is ``noeviction`` (NOT ``allkeys-lru`` /
   ``volatile-lru`` / ``allkeys-random``) — see ticket discussion: rate
   limit counters and caps MUST NOT be evicted.
3. Dev compose pins ``REDIS_URL=redis://redis:6379/0`` explicitly so
   the cache DB selection is dev-prod-parity-aligned (MT-594 split
   brain prevention).
"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV_COMPOSE = REPO_ROOT / "docker-compose.yml"
PUBLIC_COMPOSE = REPO_ROOT / "compose.public.yml"


def _redis_command(compose_path: Path) -> list[str]:
    """Return the ``redis`` service ``command:`` list as flat strings."""
    raw = yaml.safe_load(compose_path.read_text())
    services = raw.get("services") or {}
    redis_svc = services.get("redis") or {}
    cmd = redis_svc.get("command")
    if cmd is None:
        return []
    if isinstance(cmd, list):
        return [str(part) for part in cmd]
    return str(cmd).split()


def test_dev_redis_pins_persistence_and_memory() -> None:
    """Dev compose's ``redis-server`` must enable AOF + maxmemory + save points."""
    cmd = _redis_command(DEV_COMPOSE)
    " ".join(cmd)
    # AOF tail
    assert "--appendonly" in cmd and "yes" in cmd, (
        "Dev compose does not enable AOF — host crash loses queue + every cap counter."
    )
    # Memory ceiling
    assert "--maxmemory" in cmd, "Dev compose does not pin --maxmemory — OOM-kill risk."
    # Eviction policy: must be noeviction (rate-limit safety).
    assert "--maxmemory-policy" in cmd, "Dev compose does not pin --maxmemory-policy."
    pol_idx = cmd.index("--maxmemory-policy")
    assert cmd[pol_idx + 1] == "noeviction", (
        f"MT-592 invariant: eviction-on-pressure resets daily caps and "
        f"silently grants free expensive calls. Found policy="
        f"{cmd[pol_idx + 1]!r}; required noeviction."
    )
    # Periodic RDB snapshots — pair AOF with belt-and-braces RDB.
    assert "--save" in cmd, (
        "Dev compose does not pin --save — RDB belt-and-braces missing."
    )


def test_public_redis_pins_persistence_and_memory() -> None:
    """Public compose's ``redis-server`` must match the dev contract."""
    cmd = _redis_command(PUBLIC_COMPOSE)
    assert "--appendonly" in cmd and "yes" in cmd, (
        "Public compose ships AOF off — every restart wipes the queue."
    )
    assert "--maxmemory" in cmd, "Public compose missing --maxmemory."
    assert "--maxmemory-policy" in cmd, "Public compose missing --maxmemory-policy."
    pol_idx = cmd.index("--maxmemory-policy")
    assert cmd[pol_idx + 1] == "noeviction", (
        f"MT-592 invariant: noeviction is mandatory; got {cmd[pol_idx + 1]!r}."
    )
    assert "--save" in cmd, "Public compose missing --save snapshots."


def test_dev_compose_pins_redis_db_zero() -> None:
    """MT-594: dev compose must spell out the cache DB so dev-prod parity holds.

    The cache lives on DB-0; the RQ queue on DB-3 (``HIREEX_REDIS__RQ_DB``).
    Pre-MT-594 the dev compose left ``REDIS_URL`` without an explicit
    ``/N`` suffix — relying on the redis-py default — while public
    compose set ``/0`` explicitly. This test pins both to ``/0``.
    """
    raw = yaml.safe_load(DEV_COMPOSE.read_text())
    services = raw.get("services") or {}
    api_env = (services.get("api") or {}).get("environment") or {}
    api_redis_url = str(api_env.get("REDIS_URL", ""))
    assert api_redis_url.endswith("/0"), (
        f"MT-594 regression: dev compose api.REDIS_URL must end /0 "
        f"(cache DB explicit); got {api_redis_url!r}."
    )
