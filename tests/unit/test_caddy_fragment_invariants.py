"""MT-220: regression guard for ``deploy/vps/Caddyfile.fragment``.

The fragment in this tree is a pointer stub (the hosted vhost blocks are
not shipped). The CI workflow ``caddy-fragment-lint``
(``.github/workflows/ci.yml``) must exist and reference the fragment by
path so a future filename shuffle does not silently drop the lint.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FRAGMENT = REPO_ROOT / "deploy" / "vps" / "Caddyfile.fragment"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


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
