"""Refuse to run the suite against the host's own Redis / Postgres.

Test runs use throwaway containers on non-default ports. The host's
Redis on ``127.0.0.1:6379`` and Postgres on ``127.0.0.1:5432`` may be
shared with other services; tests write rate-limit counters, cache
entries and rows, and the e2e suite creates and drops databases.

Without configuration the app itself points at those host services:
``REDIS_URL`` defaults to ``redis://localhost:6379`` and
``HIREEX_DATABASE__URL`` to ``...@localhost:5432/hireex``. So the root
``conftest.py`` checks every URL the app and the test fixtures read,
before any test module is collected, and stops the run when one
resolves to a loopback address on the default port, unless the matching
opt-in is set (CI sets both: its services are throwaway containers).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import ipaddress
from urllib.parse import urlsplit

ALLOW_HOST_REDIS_ENV = "HIREEX_TEST_ALLOW_HOST_REDIS"
ALLOW_HOST_POSTGRES_ENV = "HIREEX_TEST_ALLOW_HOST_POSTGRES"

# ``core.cache.redis_helper.RedisCache`` and ``core.admin.monitoring``
# read ``REDIS_URL`` with this default (pinned by a unit test).
REDIS_CODE_DEFAULT = "redis://localhost:6379"
REDIS_DEFAULT_PORT = 6379
POSTGRES_DEFAULT_PORT = 5432

REDIS_CONTAINER_HINT = (
    "docker run --rm -d -p 127.0.0.1:56379:6379 redis:7-alpine  "
    "&& export REDIS_URL=redis://127.0.0.1:56379/0"
)
POSTGRES_CONTAINER_HINT = (
    "docker run --rm -d -e POSTGRES_PASSWORD=test -e POSTGRES_DB=hireex_test "
    "-p 127.0.0.1:55432:5432 pgvector/pgvector:pg15  "
    "&& export HIREEX_DATABASE__URL="
    "postgresql+asyncpg://postgres:test@127.0.0.1:55432/hireex_test"
)

_TRUTHY = {"1", "true", "yes"}


@dataclass(frozen=True)
class HostServiceHit:
    """One configured URL that points at a host service."""

    service: str  # "redis" | "postgres"
    source: str  # env var name, or "<name> (unset: code default)"
    target: str  # "host:port" — never credentials


def _postgres_code_default() -> str:
    from core.config import DatabaseSettings

    return str(DatabaseSettings.model_fields["url"].default)


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _host_target(url: str, default_port: int) -> str | None:
    """Return ``host:port`` when ``url`` is a loopback TCP URL on ``default_port``."""
    try:
        parts = urlsplit(url)
        port = parts.port or default_port
    except ValueError:
        return None
    if parts.scheme.startswith("unix"):
        return None
    if not _is_loopback(parts.hostname) or port != default_port:
        return None
    return f"{parts.hostname}:{port}"


def effective_urls(
    env: Mapping[str, str],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return ``(redis, postgres)`` lists of ``(source, url)`` the run would use.

    ``env`` is the process environment merged over ``.env`` (the app's
    settings read both). Code defaults apply exactly as the app applies
    them (``os.environ.get(name, default)`` / pydantic field default).
    """
    redis: list[tuple[str, str]] = []
    if "REDIS_URL" in env:
        redis.append(("REDIS_URL", env["REDIS_URL"]))
    else:
        redis.append(("REDIS_URL (unset: code default)", REDIS_CODE_DEFAULT))
    if env.get("HIREEX_REDIS__URL"):
        redis.append(("HIREEX_REDIS__URL", env["HIREEX_REDIS__URL"]))

    postgres: list[tuple[str, str]] = []
    if "HIREEX_DATABASE__URL" in env:
        postgres.append(("HIREEX_DATABASE__URL", env["HIREEX_DATABASE__URL"]))
    else:
        postgres.append(
            ("HIREEX_DATABASE__URL (unset: code default)", _postgres_code_default()),
        )
    postgres.extend(
        (name, env[name])
        for name in (
            "HIREEX_DATABASE__MAINTENANCE_URL",
            "HIREEX_TEST_DB_DSN",
            "HIREEX_DB_ADMIN_URL",
        )
        if env.get(name)
    )
    # The e2e admin DSN can also be assembled from host + port.
    if env.get("HIREEX_DB_HOST"):
        port = env.get("HIREEX_DB_PORT") or str(POSTGRES_DEFAULT_PORT)
        postgres.append(
            (
                "HIREEX_DB_HOST/HIREEX_DB_PORT",
                f"postgresql://postgres@{env['HIREEX_DB_HOST']}:{port}/postgres",
            ),
        )
    return redis, postgres


def find_host_services(env: Mapping[str, str]) -> list[HostServiceHit]:
    """Return every URL in ``env`` that hits a host service without an opt-in."""
    redis, postgres = effective_urls(env)
    hits: list[HostServiceHit] = []
    if env.get(ALLOW_HOST_REDIS_ENV, "").strip().lower() not in _TRUTHY:
        for source, url in redis:
            target = _host_target(url, REDIS_DEFAULT_PORT)
            if target:
                hits.append(HostServiceHit("redis", source, target))
    if env.get(ALLOW_HOST_POSTGRES_ENV, "").strip().lower() not in _TRUTHY:
        for source, url in postgres:
            target = _host_target(url, POSTGRES_DEFAULT_PORT)
            if target:
                hits.append(HostServiceHit("postgres", source, target))
    return hits


def refusal_message(hits: list[HostServiceHit]) -> str:
    """Explain why the run stopped and how to point it at throwaway services."""
    lines = [
        "Refusing to run the tests against host services "
        "(they may be shared with other services):",
    ]
    lines += [f"  - {h.source} -> {h.service} at {h.target}" for h in hits]
    lines.append(
        "Test runs use throwaway containers on non-default ports. Either:",
    )
    if any(h.service == "redis" for h in hits):
        lines.append(f"  Redis:    {REDIS_CONTAINER_HINT}")
        lines.append(
            f"            or set {ALLOW_HOST_REDIS_ENV}=1 if that Redis is "
            "itself a throwaway (CI service).",
        )
    if any(h.service == "postgres" for h in hits):
        lines.append(f"  Postgres: {POSTGRES_CONTAINER_HINT}")
        lines.append(
            f"            or set {ALLOW_HOST_POSTGRES_ENV}=1 if that Postgres "
            "is itself a throwaway (CI service).",
        )
    return "\n".join(lines)
