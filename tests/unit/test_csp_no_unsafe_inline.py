"""MT-180: CSP must drop ``script-src 'unsafe-inline'``.

The previous Caddy CSP gave the operator a comforting "we have a CSP"
feeling while granting the attacker zero added friction — every modern
XSS payload uses an inline ``<script>`` and ``unsafe-inline`` waves
them through. The fix:

* ``web/middleware.ts`` builds a per-request nonce + sets a stricter
  ``Content-Security-Policy`` on the response.
* Inline ``<script>`` tags carry ``nonce={csp_nonce}`` so they remain
  executable under the strict policy.
* Caddy's fallback CSP no longer ships ``'unsafe-inline'`` for
  ``script-src``.
"""

from __future__ import annotations

from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[2]
CADDY_FRAGMENT = REPO_ROOT / "deploy" / "vps" / "Caddyfile.fragment"
WEB_MIDDLEWARE = REPO_ROOT / "web" / "middleware.ts"
ROOT_LAYOUT = REPO_ROOT / "web" / "src" / "app" / "layout.tsx"
LOCALE_LAYOUT = REPO_ROOT / "web" / "src" / "app" / "[locale]" / "layout.tsx"
THEME_BOOT = REPO_ROOT / "web" / "src" / "components" / "theme-preset-boot-script.tsx"


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def test_caddy_no_unsafe_inline_in_script_src() -> None:
    text = _read(CADDY_FRAGMENT)
    # Find every script-src directive and assert none allow inline.
    for match in re.finditer(r"script-src[^;\"]*", text):
        assert "'unsafe-inline'" not in match.group(0), (
            f"Caddy fragment ships script-src 'unsafe-inline' (MT-180): "
            f"{match.group(0)!r}"
        )


def test_middleware_builds_per_request_csp_nonce() -> None:
    text = _read(WEB_MIDDLEWARE)
    assert "Content-Security-Policy" in text, (
        "web/middleware.ts must set a CSP header (MT-180)"
    )
    assert "nonce-" in text, (
        "web/middleware.ts must include a nonce in the CSP (MT-180)"
    )
    assert "'unsafe-inline'" not in re.search(
        r"script-src[^`\"]*",
        text,
    ).group(0), "middleware CSP must not allow script unsafe-inline (MT-180)"


def test_inline_scripts_carry_nonce() -> None:
    """Every developer-authored inline <script> must accept a nonce prop."""
    for path, label in (
        (THEME_BOOT, "theme-preset-boot-script"),
        (LOCALE_LAYOUT, "[locale]/layout.tsx RTL script"),
    ):
        text = _read(path)
        assert "nonce" in text, f"{label} inline script missing nonce wiring (MT-180)"


def test_root_layout_reads_nonce_from_headers() -> None:
    text = _read(ROOT_LAYOUT)
    assert "x-hireex-csp-nonce" in text, (
        "root layout must read the per-request nonce from headers() (MT-180)"
    )


def test_caddy_hsts_includes_preload() -> None:
    """HSTS without ``preload`` blocks Chrome HSTS-preload submission."""
    text = _read(CADDY_FRAGMENT)
    for match in re.finditer(r'Strict-Transport-Security\s+"([^"]+)"', text):
        directives = match.group(1)
        assert "preload" in directives, (
            f"HSTS missing 'preload' (MT-180): {directives!r}"
        )
