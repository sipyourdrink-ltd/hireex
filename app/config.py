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

DEFAULT_SMTP_TIMEOUT_SECONDS = 10.0
MIN_SMTP_TIMEOUT_SECONDS = 0.1
MAX_SMTP_TIMEOUT_SECONDS = 60.0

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


def _validate_smtp(smtp_url: object, smtp_from: object, smtp_timeout_seconds: object) -> None:
    """Validate the optional SMTP pair; both unset is the disabled state.

    Messages never echo the URL or either address: the URL may carry
    credentials and the address is caller-supplied input.
    """
    if smtp_url is None and smtp_from is None:
        return
    if smtp_url is None:
        raise ValueError("HIREEX_SMTP_URL is required when HIREEX_SMTP_FROM is set")
    if smtp_from is None:
        raise ValueError("HIREEX_SMTP_FROM is required when HIREEX_SMTP_URL is set")
    if not isinstance(smtp_url, str):
        raise ValueError("HIREEX_SMTP_URL must be a string")
    url = smtp_url.strip()
    if not url or url != smtp_url or any(character.isspace() for character in url):
        raise ValueError("HIREEX_SMTP_URL must not be empty or contain whitespace")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ValueError("HIREEX_SMTP_URL must be an smtp:// or smtps:// URL") from None
    if parts.scheme not in ("smtp", "smtps") or not parts.hostname:
        raise ValueError("HIREEX_SMTP_URL must be an smtp:// or smtps:// URL with a host")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("HIREEX_SMTP_URL must not include a path, query, or fragment")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("HIREEX_SMTP_URL has an invalid port") from None
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("HIREEX_SMTP_URL has an invalid port")
    hostname = parts.hostname
    if not hostname or hostname != hostname.encode("ascii", "ignore").decode("ascii"):
        raise ValueError("HIREEX_SMTP_URL must be an smtp:// or smtps:// URL with a host")
    if len(hostname) > 253 or not all(
        _HOSTNAME_LABEL.fullmatch(label) for label in hostname.split(".")
    ):
        raise ValueError("HIREEX_SMTP_URL must be an smtp:// or smtps:// URL with a host")
    if not isinstance(smtp_from, str):
        raise ValueError("HIREEX_SMTP_FROM must be an email address")
    address = smtp_from.strip()
    if (
        not address
        or address != smtp_from.strip()
        or len(address) > 320
        or address.count("@") != 1
        or address.startswith("@")
        or address.endswith("@")
        or any(character.isspace() for character in address)
        or "." not in address.split("@", 1)[1]
    ):
        raise ValueError("HIREEX_SMTP_FROM must be an email address")
    if not isinstance(smtp_timeout_seconds, (int, float)) or isinstance(
        smtp_timeout_seconds, bool
    ):
        raise ValueError("smtp_timeout_seconds must be a number")
    if not (MIN_SMTP_TIMEOUT_SECONDS <= float(smtp_timeout_seconds) <= MAX_SMTP_TIMEOUT_SECONDS):
        raise ValueError("smtp_timeout_seconds must be between 0.1 and 60 seconds")


_MAX_OPERATOR_TEXT = 200
_MAX_PUBLIC_URL = 500


def _operator_text(name: str, value: object) -> str | None:
    """One line of operator-supplied public text; blank means unset."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    text = value.strip()
    if len(text) > _MAX_OPERATOR_TEXT or not text.isprintable():
        raise ValueError(f"{name} must be one line of at most {_MAX_OPERATOR_TEXT} characters")
    return text


def _public_url(name: str, value: object) -> str | None:
    """A web address shown to visitors, so it never carries credentials."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    message = f"{name} must be an http:// or https:// URL without credentials"
    if not isinstance(value, str):
        raise ValueError(message)
    url = value.strip()
    if len(url) > _MAX_PUBLIC_URL or not url.isprintable() or " " in url:
        raise ValueError(message)
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ValueError(message) from None
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        raise ValueError(message)
    return url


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
    # Production SMTP (both must be set together; both unset disables mail).
    # The URL may carry credentials, so it stays out of ``repr`` and errors.
    smtp_url: str | None = field(default=None, repr=False)
    smtp_from: str | None = field(default=None, repr=False)
    smtp_timeout_seconds: float = field(
        default=DEFAULT_SMTP_TIMEOUT_SECONDS, repr=False
    )
    demo_mode: bool = False
    demo_seed: Path | None = field(default=None, repr=False)
    demo_reset_on_start: bool = False
    # Shown on the "About this installation" page (LICENSE section 9.8).
    operator_name: str | None = None
    operator_contact: str | None = None
    source_url: str | None = None
    privacy_url: str | None = None

    def __post_init__(self) -> None:
        _validate_url("database_url", self.database_url)
        _validate_url("redis_url", self.redis_url)
        object.__setattr__(self, "allowed_hosts", _normalize_hosts(self.allowed_hosts))
        if self.allow_remote and self.local_single_user:
            raise ValueError("remote access requires authenticated mode")
        _validate_secret(self.jwt_secret)
        _validate_smtp(self.smtp_url, self.smtp_from, self.smtp_timeout_seconds)
        object.__setattr__(self, "smtp_timeout_seconds", float(self.smtp_timeout_seconds))
        object.__setattr__(self, "data_dir", _normalize_data_dir(self.data_dir))
        object.__setattr__(self, "demo_seed", _normalize_data_dir(self.demo_seed))
        for name in ("operator_name", "operator_contact"):
            value = _operator_text(f"HIREEX_{name.upper()}", getattr(self, name))
            object.__setattr__(self, name, value)
        for name in ("source_url", "privacy_url"):
            value = _public_url(f"HIREEX_{name.upper()}", getattr(self, name))
            object.__setattr__(self, name, value)
        self.validate_for_startup()
        if self.allow_remote and self.data_dir is None:
            raise ValueError("remote access requires an explicit data_dir")
        if not self.allow_remote:
            for host in self.allowed_hosts:
                if not _is_loopback(host):
                    raise ValueError(
                        f"non-remote mode requires loopback allowed hosts, got {host!r}"
                    )
        if self.demo_mode:
            if self.local_single_user:
                raise ValueError("demo mode requires authenticated mode")
            if not self.allow_remote:
                raise ValueError("demo mode requires remote access")
            if self.data_dir is None:
                raise ValueError("demo mode requires an explicit data_dir")
            if self.demo_seed is None:
                raise ValueError("demo mode requires an explicit seed directory")
            if self.demo_reset_on_start:
                raise ValueError("demo reset must be explicit, never automatic at startup")

    @property
    def operator_missing(self) -> bool:
        """A multi-user service that does not say who runs it and how to reach them."""
        return not self.local_single_user and not (self.operator_name and self.operator_contact)

    @property
    def smtp_enabled(self) -> bool:
        """True only when a complete SMTP pair is configured."""
        return self.smtp_url is not None and self.smtp_from is not None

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
    raw_seed = env.get("HIREEX_DEMO_SEED")
    if raw_seed is not None and not raw_seed.strip():
        raise ValueError("demo_seed must not be blank")
    smtp_url = env.get("HIREEX_SMTP_URL") or None
    smtp_from = env.get("HIREEX_SMTP_FROM") or None
    smtp_timeout_seconds = DEFAULT_SMTP_TIMEOUT_SECONDS
    raw_timeout = env.get("HIREEX_SMTP_TIMEOUT_SECONDS")
    if raw_timeout is not None:
        try:
            smtp_timeout_seconds = float(raw_timeout)
        except ValueError:
            raise ValueError("HIREEX_SMTP_TIMEOUT_SECONDS must be a number") from None
    return Settings(
        database_url=env.get("HIREEX_DATABASE_URL", DEFAULT_DATABASE_URL),
        redis_url=env.get("HIREEX_REDIS_URL", DEFAULT_REDIS_URL),
        local_single_user=_parse_bool(env, "HIREEX_LOCAL_SINGLE_USER", True),
        allowed_hosts=(_parse_allowed_hosts(hosts) if hosts is not None else LOOPBACK_HOSTS),
        allow_remote=_parse_bool(env, "HIREEX_ALLOW_REMOTE", False),
        jwt_secret=env.get("HIREEX_JWT_SECRET"),
        data_dir=Path(raw_data_dir) if raw_data_dir is not None else None,
        smtp_url=smtp_url,
        smtp_from=smtp_from,
        smtp_timeout_seconds=smtp_timeout_seconds,
        demo_mode=_parse_bool(env, "HIREEX_DEMO_MODE", False),
        demo_seed=Path(raw_seed) if raw_seed is not None else None,
        demo_reset_on_start=_parse_bool(env, "HIREEX_DEMO_RESET_ON_START", False),
        operator_name=env.get("HIREEX_OPERATOR_NAME"),
        operator_contact=env.get("HIREEX_OPERATOR_CONTACT"),
        source_url=env.get("HIREEX_SOURCE_URL"),
        privacy_url=env.get("HIREEX_PRIVACY_URL"),
    )
