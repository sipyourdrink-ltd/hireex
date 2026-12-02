"""MT-186: CORS allow-lists must be pinned, not wildcards.

Wildcards (``["*"]``) work today only because Starlette echoes the
request's actual methods/headers, but they survive refactors as a
*policy statement*. The moment a future ``allow_origins=["*"]`` typo
escapes review (a ``cors_dev`` shortcut, a debug branch), wildcards on
credentialed CORS become an account-takeover primitive.

These tests pin the contract:

* No wildcard methods or headers in ``api/main.py``.
* The Caddy fragment matches the FastAPI allow-list verbatim so a
  request waved through one layer is never silently stripped at the
  next.
"""

from __future__ import annotations

from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[2]
API_MAIN = REPO_ROOT / "api" / "main.py"
CADDY_FRAGMENT = REPO_ROOT / "deploy" / "vps" / "Caddyfile.fragment"


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def test_api_main_no_wildcard_allow_methods() -> None:
    text = _read(API_MAIN)
    # Reject any literal ``allow_methods=["*"]`` or ``=("*",)`` shape.
    assert not re.search(
        r'allow_methods\s*=\s*[\[\(]\s*"\*"',
        text,
    ), "api/main.py uses wildcard CORS allow_methods (MT-186)"


def test_api_main_no_wildcard_allow_headers() -> None:
    text = _read(API_MAIN)
    assert not re.search(
        r'allow_headers\s*=\s*[\[\(]\s*"\*"',
        text,
    ), "api/main.py uses wildcard CORS allow_headers (MT-186)"


def test_api_main_pins_expected_methods() -> None:
    text = _read(API_MAIN)
    for verb in ("GET", "POST", "PATCH", "DELETE", "OPTIONS"):
        assert f'"{verb}"' in text, (
            f"api/main.py CORS allow_methods missing {verb} (MT-186)"
        )


def test_api_main_pins_expected_headers() -> None:
    text = _read(API_MAIN)
    for header in (
        "Authorization",
        "Content-Type",
        "X-Request-ID",
        "X-CSRF-Token",
    ):
        assert f'"{header}"' in text, (
            f"api/main.py CORS allow_headers missing {header} (MT-186)"
        )


def test_caddy_fragment_methods_match_fastapi() -> None:
    """Caddy's Allow-Methods header MUST mirror the FastAPI allow-list."""
    caddy = _read(CADDY_FRAGMENT)
    # Must NOT advertise PUT (FastAPI no longer accepts it).
    assert "PUT" not in re.search(
        r'Access-Control-Allow-Methods\s+"([^"]+)"',
        caddy,
    ).group(1), "Caddy fragment still advertises PUT — out of sync (MT-186)"
    for verb in ("GET", "POST", "PATCH", "DELETE", "OPTIONS"):
        assert verb in caddy, f"Caddy fragment missing {verb} in Allow-Methods (MT-186)"


def test_caddy_fragment_headers_match_fastapi() -> None:
    caddy = _read(CADDY_FRAGMENT)
    for header in (
        "Authorization",
        "Content-Type",
        "X-Request-ID",
        "X-CSRF-Token",
        "Accept-Language",
    ):
        assert header in caddy, (
            f"Caddy fragment missing {header} in Allow-Headers (MT-186)"
        )
