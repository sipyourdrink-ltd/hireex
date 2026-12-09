"""Runtime configuration for Hireex.

Settings are parsed from an explicit mapping supplied by the caller. No module in
this package reads a ``.env`` file, the process environment, or any other ambient
source, so tests and deployments control configuration exactly. Every invariant
lives in :class:`Settings` itself, so direct construction is as safe as
``load_settings``. Secret and credential-bearing values stay out of ``repr`` and
error messages.

Deployment contract: ``HIREEX_DATA_DIR`` names the persistent directory for
per-user settings mirror files. It is optional for Lite/development, where
``create_app`` falls back to this repository's ignored ``data/users`` directory
only when neither configuration nor an explicit argument supplies one. Remote
authenticated deployments must set an explicit non-empty data directory; shared
remote storage never uses the repository fallback.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

LOOPBACK_HOSTS: tuple[str, ...] = ("localhost", "127.0.0.1", "::1")

DEFAULT_DATABASE_URL = "postgresql+asyncpg://hireex@127.0.0.1:5432/hireex"
DEFAULT_REDIS_URL = "redis://127.0.0.1:6379/0"

MIN_JWT_SECRET_LENGTH = 32

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})

_HOSTNAME_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _parse_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ValueError(f"{key} must be a boolean value")


def _parse_allowed_hosts(raw: str) -> tuple[str, ...]:
    return tuple(raw.split(","))


def _validate_url(name: str, value: object) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    if not value or any(character.isspace() for character in value):
        raise ValueError(f"{name} must not be empty or contain whitespace")
    try:
        parts = urlsplit(value)
    except ValueError:
        raise ValueError(f"{name} must be an absolute URL") from None
    if not parts.scheme or not parts.netloc or not parts.hostname:
        raise ValueError(f"{name} must be an absolute URL")
    try:
        _ = parts.port
    except ValueError:
        raise ValueError(f"{name} must be an absolute URL") from None


def _normalize_host(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValueError("allowed host must be a string")
    if not raw.strip():
        raise ValueError("allowed host must not be blank")
    host = raw.strip().lower()
    if any(character.isspace() for character in host):
        raise ValueError("allowed host must not contain whitespace")
    if "*" in host:
        raise ValueError("allowed host must not be a wildcard")
    if host.startswith("[") or host.endswith("]"):
        if not (host.startswith("[") and host.endswith("]")):
            raise ValueError("allowed host is malformed")
        try:
            return str(ipaddress.IPv6Address(host[1:-1]))
        except ValueError:
            raise ValueError("bracketed allowed host must be a valid IPv6 address") from None
    if ":" in host:
        try:
            return str(ipaddress.IPv6Address(host))
        except ValueError:
            raise ValueError("allowed host must not contain a port") from None
    if "://" in host or "/" in host:
        raise ValueError("allowed host is malformed")
    if len(host) > 253 or not all(_HOSTNAME_LABEL.fullmatch(label) for label in host.split(".")):
        raise ValueError("allowed host is malformed")
    return host


def _normalize_hosts(hosts: object) -> tuple[str, ...]:
    if isinstance(hosts, str) or not isinstance(hosts, tuple):
        raise ValueError("allowed_hosts must be a sequence of allowed host strings")
    if not hosts:
        raise ValueError("allowed host list must not be empty")
    normalized = []
    for host in hosts:
        candidate = _normalize_host(host)
        if candidate not in normalized:
            normalized.append(candidate)
    return tuple(normalized)


def _normalize_data_dir(value: object) -> Path | None:
    if value is None:
        return None
    if isinstance(value, str):
        if not value.strip():
            raise ValueError("data_dir must not be blank")
        return Path(value)
    if isinstance(value, Path):
        return value
    raise ValueError("data_dir must be a path")


def _validate_secret(secret: object) -> None:
    if secret is None:
        return
    if not isinstance(secret, str):
        raise ValueError("jwt_secret must be a string")
    if not secret or not secret.strip():
        raise ValueError("jwt_secret must not be blank")
    if secret != secret.strip():
        raise ValueError("jwt_secret must not have leading or trailing whitespace")
    if len(secret) < MIN_JWT_SECRET_LENGTH:
        raise ValueError(f"jwt_secret must be at least {MIN_JWT_SECRET_LENGTH} characters")


def _is_loopback(host: str) -> bool:
    return host in LOOPBACK_HOSTS


@dataclass(frozen=True)
class Settings:
    """Validated runtime configuration.

    Defaults describe the passwordless loopback-only Lite mode. Every instance,
    however it is constructed, is checked for safe exposure and for the secrets
    its mode requires.
    """

    database_url: str = field(default=DEFAULT_DATABASE_URL, repr=False)
    redis_url: str = field(default=DEFAULT_REDIS_URL, repr=False)
    local_single_user: bool = True
    allowed_hosts: tuple[str, ...] = LOOPBACK_HOSTS
    allow_remote: bool = False
    jwt_secret: str | None = field(default=None, repr=False)
    data_dir: Path | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        _validate_url("database_url", self.database_url)
        _validate_url("redis_url", self.redis_url)
        object.__setattr__(self, "allowed_hosts", _normalize_hosts(self.allowed_hosts))
        if self.allow_remote and self.local_single_user:
            raise ValueError("remote access requires authenticated mode")
        _validate_secret(self.jwt_secret)
        object.__setattr__(self, "data_dir", _normalize_data_dir(self.data_dir))
        self.validate_for_startup()
        if self.allow_remote and self.data_dir is None:
            raise ValueError("remote access requires an explicit data_dir")
        if not self.allow_remote:
            for host in self.allowed_hosts:
                if not _is_loopback(host):
                    raise ValueError(
                        f"non-remote mode requires loopback allowed hosts, got {host!r}"
                    )

    def validate_for_startup(self) -> None:
        """Reject modes that cannot be served safely.

        Construction always runs this check; callers may rerun it before binding a
        port.
        """

        if not self.local_single_user and self.jwt_secret is None:
            raise ValueError("authenticated mode requires an explicit JWT secret")


def load_settings(env: Mapping[str, str]) -> Settings:
    """Build settings from an explicit mapping of environment-style strings."""

    hosts = env.get("HIREEX_ALLOWED_HOSTS")
    raw_data_dir = env.get("HIREEX_DATA_DIR")
    if raw_data_dir is not None and not raw_data_dir.strip():
        raise ValueError("data_dir must not be blank")
    return Settings(
        database_url=env.get("HIREEX_DATABASE_URL", DEFAULT_DATABASE_URL),
        redis_url=env.get("HIREEX_REDIS_URL", DEFAULT_REDIS_URL),
        local_single_user=_parse_bool(env, "HIREEX_LOCAL_SINGLE_USER", True),
        allowed_hosts=(_parse_allowed_hosts(hosts) if hosts is not None else LOOPBACK_HOSTS),
        allow_remote=_parse_bool(env, "HIREEX_ALLOW_REMOTE", False),
        jwt_secret=env.get("HIREEX_JWT_SECRET"),
        data_dir=Path(raw_data_dir) if raw_data_dir is not None else None,
    )
