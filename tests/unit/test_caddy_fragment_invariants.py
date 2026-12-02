"""MT-220: regression guard for ``deploy/vps/Caddyfile.fragment``.

The fragment is the cross-repo source of truth that the operator pastes
into the homepage repo's Caddyfile. Two invariants matter:

1. Every ``reverse_proxy`` block MUST forward ``X-Forwarded-For`` so
   FastAPI's ``RateLimiterMiddleware`` and GoTrue's per-IP cap
   (``GOTRUE_RATE_LIMIT_HEADER`` from MT-636) see the real visitor IP.
2. The CI workflow ``caddy-fragment-lint`` (``.github/workflows/ci.yml``)
   exists and references the fragment by path so a future filename
   shuffle does not silently drop the lint.

These pure-python tests run in unit-test latency and surface regressions
locally before a PR even leaves the developer's machine.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FRAGMENT = REPO_ROOT / "deploy" / "vps" / "Caddyfile.fragment"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _strip_caddy_comments(text: str) -> str:
    """Remove ``#``-prefixed comments, preserving line numbers via newlines."""
    out: list[str] = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            out.append("")
        else:
            # Trim trailing inline comments but keep directives intact.
            hash_at = line.find("#")
            if hash_at > 0 and line[hash_at - 1].isspace():
                out.append(line[:hash_at].rstrip())
            else:
                out.append(line)
    return "\n".join(out)


def test_every_reverse_proxy_forwards_xff() -> None:
    """Every active ``reverse_proxy`` block must carry ``X-Forwarded-For``.

    Counts ``reverse_proxy`` directives outside comments and asserts the
    same number of ``header_up X-Forwarded-For`` lines exist in active
    config (one per block — the directive is per-block, not per-file).
    """
    assert FRAGMENT.exists(), f"Caddyfile.fragment missing at {FRAGMENT}"
    text = _strip_caddy_comments(FRAGMENT.read_text(encoding="utf-8"))
    rp_lines = [
        ln for ln in text.splitlines() if ln.strip().startswith("reverse_proxy ")
    ]
    xff_lines = [ln for ln in text.splitlines() if "header_up X-Forwarded-For" in ln]
    assert len(rp_lines) > 0, (
        "No reverse_proxy directives found — fragment may be empty or "
        "the parser comment-stripper is over-aggressive."
    )
    assert len(xff_lines) >= len(rp_lines), (
        f"Caddyfile.fragment has {len(rp_lines)} reverse_proxy blocks "
        f"but only {len(xff_lines)} 'header_up X-Forwarded-For' lines — "
        "every public-facing block must forward the visitor IP "
        "(MT-220, paired with MT-636 GoTrue per-IP rate-limit). "
        f"reverse_proxy lines: {rp_lines}"
    )


def test_xff_invariant_documented_in_fragment() -> None:
    """The MT-220 invariant comment must remain in the fragment.

    A future cleanup PR that removes the comment block leaves nothing
    explaining WHY every block needs ``header_up X-Forwarded-For``;
    this test makes the comment a load-bearing artefact.
    """
    text = FRAGMENT.read_text(encoding="utf-8")
    assert "MT-220" in text, (
        "Caddyfile.fragment must keep the MT-220 INVARIANT comment "
        "documenting why every reverse_proxy block forwards "
        "X-Forwarded-For — see GoTrue per-IP rate-limit context."
    )
    assert "X-Forwarded-For" in text, (
        "Caddyfile.fragment must reference X-Forwarded-For in its docs."
    )


def test_ci_workflow_lints_the_fragment() -> None:
    """``ci.yml`` must contain the ``caddy-fragment-lint`` job.

    A typo in the path or a job rename here is the silent failure
    mode the lint was designed to catch.
    """
    assert CI_WORKFLOW.exists(), f"ci.yml missing at {CI_WORKFLOW}"
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "caddy-fragment-lint:" in text, (
        "ci.yml must declare the caddy-fragment-lint job (MT-220)."
    )
    assert "deploy/vps/Caddyfile.fragment" in text, (
        "ci.yml caddy-fragment-lint must reference the fragment by path."
    )
