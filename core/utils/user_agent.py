"""Honest outbound User-Agent shared by every job source and signal adapter.

The header identifies the software and, when the operator sets one, a
contact for the instance:

* ``HireEx/<version>`` when ``HIREEX_HTTP__CONTACT`` is empty (default);
* ``HireEx/<version> (+<contact>)`` otherwise.

No browser-class prefix is ever sent; an upstream that refuses this
User-Agent is treated as unavailable, not worked around.
"""

from __future__ import annotations

from functools import lru_cache
from importlib import metadata
from pathlib import Path

import tomli

_DIST_NAME = "hireex-rebirth"
_PRODUCT = "HireEx"


@lru_cache(maxsize=1)
def package_version() -> str:
    """Return the installed package version, falling back to pyproject."""
    try:
        return metadata.version(_DIST_NAME)
    except metadata.PackageNotFoundError:
        pass
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    try:
        with pyproject.open("rb") as fp:
            version = tomli.load(fp).get("project", {}).get("version")
    except (OSError, tomli.TOMLDecodeError):
        version = None
    return str(version) if version else "0"


def _configured_contact() -> str:
    """Read the operator contact from ``HIREEX_HTTP__CONTACT`` (env / .env)."""
    from core.config import HttpSettings  # local import: avoid config import cycle

    try:
        return (HttpSettings().contact or "").strip()
    except Exception:  # malformed .env must not break outbound fetches
        return ""


def user_agent(contact: str | None = None) -> str:
    """Build the outbound User-Agent.

    Args:
        contact: Explicit contact string; ``None`` reads the operator
            setting. Whitespace and parentheses are stripped so the value
            cannot break the header's comment syntax.
    """
    raw = _configured_contact() if contact is None else contact
    cleaned = " ".join(raw.replace("(", " ").replace(")", " ").split())
    base = f"{_PRODUCT}/{package_version()}"
    return f"{base} (+{cleaned})" if cleaned else base


__all__ = ("package_version", "user_agent")
