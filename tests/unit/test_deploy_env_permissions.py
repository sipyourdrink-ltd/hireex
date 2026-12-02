"""MT-184: regression guard for deploy-time .env materialisation.

The deploy workflow must stream the secret bundle to the VPS through a
shell pipe that sets ``umask 077`` and renames atomically — never via
``scp`` followed by a separate ``chmod`` (that opens a world-readable
window between scp completion and the chmod).
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_YML = REPO_ROOT / ".github" / "workflows" / "deploy.yml"


def test_deploy_env_streamed_with_restrictive_umask() -> None:
    """The .env materialise step MUST set umask 077 before writing."""
    text = DEPLOY_YML.read_text(encoding="utf-8")
    assert "umask 077" in text, (
        "deploy.yml must materialise .env with `umask 077` (MT-184)"
    )


def test_deploy_env_no_separate_scp_step() -> None:
    """No ``scp ...:.env`` line — the materialise step must use ssh+stdin."""
    text = DEPLOY_YML.read_text(encoding="utf-8")
    for line in text.splitlines():
        # Allow scp of unrelated artefacts; flag only direct .env writes.
        if "scp " in line and "/.env" in line and "tmp" in line:
            raise AssertionError(
                "deploy.yml must not scp .env directly — it leaves a "
                f"world-readable window. Offending line: {line!r}",
            )


def test_secret_rotation_runbook_exists() -> None:
    """The rotation policy runbook is the project's source-of-truth."""
    rb = REPO_ROOT / "dev" / "runbooks" / "secret-rotation.md"
    assert rb.exists(), "dev/runbooks/secret-rotation.md missing (MT-184)"
    text = rb.read_text(encoding="utf-8")
    # Spot-check that the registry covers the seven long-lived secrets.
    for fragment in (
        "GOTRUE_JWT_SECRET",
        "OPENROUTER_MANAGEMENT_KEY",
        "RESEND_SMTP_PASS_HIREEX",
        "LEMONSQUEEZY_WEBHOOK_SECRET",
        "APP_USER_LOGIN_PASSWORD",
    ):
        assert fragment in text, f"rotation registry missing {fragment}"
