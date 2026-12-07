"""Runtime configuration for Hireex.

Settings are parsed from an explicit mapping supplied by the caller. No module in
this package reads a ``.env`` file, the process environment, or any other ambient
source, so tests and deployments control configuration exactly.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

LOOPBACK_HOSTS: tuple[str, ...] = ("localhost", "127.0.0.1", "::1")

DEFAULT_DATABASE_URL = "postgresql+asyncpg://hireex@127.0.0.1:5432/hireex"
DEFAULT_REDIS_URL = "redis://127.0.0.1:6379/0"

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def _parse_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ValueError(f"{key} must be a boolean value, got {raw!r}")


def _parse_allowed_hosts(raw: str) -> tuple[str, ...]:
    hosts = tuple(
        host.strip().lower().removeprefix("[").removesuffix("]")
        for host in raw.split(",")
        if host.strip()
    )
    if not hosts:
        raise ValueError("HIREEX_ALLOWED_HOSTS must list at least one host")
    for host in hosts:
        if host == "*" or "://" in host or "/" in host:
            raise ValueError(f"HIREEX_ALLOWED_HOSTS contains an invalid host: {host!r}")
        if ":" in host and host != "::1":
            raise ValueError(f"HIREEX_ALLOWED_HOSTS contains an invalid host: {host!r}")
    return hosts


def _optional_secret(raw: str | None) -> str | None:
    if raw is None:
        return None
    secret = raw.strip()
    return secret or None


def _is_loopback(host: str) -> bool:
    return host in LOOPBACK_HOSTS


def _require_url(name: str, value: str) -> str:
    if not value.strip():
        raise ValueError(f"{name} must not be empty")
    parts = urlsplit(value)
    if not parts.scheme or not parts.netloc:
        raise ValueError(f"{name} must be an absolute URL, got {value!r}")
    return value


@dataclass(frozen=True)
class Settings:
    """Validated runtime configuration.

    Defaults describe the passwordless loopback-only Lite mode. Authenticated or
    remote deployments must supply explicitly configured values and a JWT secret.
    """

    database_url: str = DEFAULT_DATABASE_URL
    redis_url: str = DEFAULT_REDIS_URL
    local_single_user: bool = True
    allowed_hosts: tuple[str, ...] = LOOPBACK_HOSTS
    allow_remote: bool = False
    jwt_secret: str | None = None

    def __post_init__(self) -> None:
        _require_url("database_url", self.database_url)
        _require_url("redis_url", self.redis_url)
        if not self.allowed_hosts:
            raise ValueError("allowed_hosts must list at least one host")
        if self.allow_remote and self.local_single_user:
            raise ValueError("remote access requires authenticated mode")
        if not self.allow_remote:
            for host in self.allowed_hosts:
                if not _is_loopback(host):
                    raise ValueError(
                        f"non-remote mode requires loopback allowed hosts, got {host!r}"
                    )

    def validate_for_startup(self) -> bool:
        """Reject modes that cannot be served safely; called before binding a port."""

        if not self.local_single_user and self.jwt_secret is None:
            raise ValueError("authenticated mode requires an explicit JWT secret")
        if self.allow_remote and self.jwt_secret is None:
            raise ValueError("remote access requires an explicit JWT secret")
        return True


def load_settings(env: Mapping[str, str]) -> Settings:
    """Build settings from an explicit mapping of environment-style strings."""

    hosts = env.get("HIREEX_ALLOWED_HOSTS")
    return Settings(
        database_url=_require_url(
            "database_url", env.get("HIREEX_DATABASE_URL", DEFAULT_DATABASE_URL)
        ),
        redis_url=_require_url("redis_url", env.get("HIREEX_REDIS_URL", DEFAULT_REDIS_URL)),
        local_single_user=_parse_bool(env, "HIREEX_LOCAL_SINGLE_USER", True),
        allowed_hosts=_parse_allowed_hosts(hosts) if hosts is not None else LOOPBACK_HOSTS,
        allow_remote=_parse_bool(env, "HIREEX_ALLOW_REMOTE", False),
        jwt_secret=_optional_secret(env.get("HIREEX_JWT_SECRET")),
    )
