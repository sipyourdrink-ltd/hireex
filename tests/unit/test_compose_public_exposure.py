"""MT-218: regression guards for the dev + public compose files.

* The dev ``docker-compose.yml`` MUST bind every published port to
  ``127.0.0.1`` so a mis-deploy onto a public host cannot expose db /
  redis / api / web to the internet.
* The self-hoster ``compose.public.yml`` MUST refuse to start without
  explicit ``POSTGRES_*`` env vars (the previous baked-in
  ``hireex/hireex`` defaults shipped a public DB on day 1).
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV_COMPOSE = REPO_ROOT / "docker-compose.yml"
PUBLIC_COMPOSE = REPO_ROOT / "compose.public.yml"

# ``- "host:container:container"`` (loopback) or ``- "container:container"``
# (no host bind, internal-only) — both are acceptable.
_PUBLIC_BIND_RE = re.compile(
    r'^\s*-\s*"(?!127\.0\.0\.1:)(?:\d{1,5}):\d{1,5}"\s*$',
)


def test_dev_compose_publishes_only_to_loopback() -> None:
    """Every host-bound ``ports`` entry must prefix ``127.0.0.1:``."""
    text = DEV_COMPOSE.read_text(encoding="utf-8")
    offenders = [line for line in text.splitlines() if _PUBLIC_BIND_RE.match(line)]
    assert not offenders, (
        "docker-compose.yml exposes ports to 0.0.0.0 (MT-218): " + "; ".join(offenders)
    )


@pytest.mark.parametrize(
    "var",
    ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"],
)
def test_public_compose_requires_postgres_creds(var: str) -> None:
    """``compose.public.yml`` must use ``${VAR:?...}`` so missing creds halt boot."""
    text = PUBLIC_COMPOSE.read_text(encoding="utf-8")
    pattern = f"${{{var}:?"
    assert pattern in text, (
        f"compose.public.yml must require {var} via ${{{var}:?...}} (MT-218)"
    )


def test_public_compose_no_default_credentials() -> None:
    """The literal ``hireex`` default for user/password must be gone."""
    text = PUBLIC_COMPOSE.read_text(encoding="utf-8")
    assert "POSTGRES_PASSWORD: hireex" not in text
    # Reject the legacy DSN that hardcoded ``hireex:hireex@db``.
    assert "hireex:hireex@db" not in text
