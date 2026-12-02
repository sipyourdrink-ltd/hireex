"""MT-97 — onboarding autosaves the parsed draft to ``localStorage``.

The 5-step wizard was ripped in MT-290..295 (commit ``a63c216``); the
single-page onboarding-client took its place. MT-298 then wired a
``localStorage`` checkpoint of the parsed draft (commit ``cdbb4e2``) so
a Cmd-R during the review stage no longer dumps the user back to the
empty dropzone — the original MT-97 customer-visible failure mode.

This test pins both halves of the closure: the wizard-client file is
gone, and the onboarding-client carries the v1 storage key + 24 h TTL.
"""

from __future__ import annotations

from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_ONBOARDING_CLIENT = (
    _REPO
    / "web"
    / "src"
    / "app"
    / "[locale]"
    / "(main)"
    / "onboarding"
    / "_components"
    / "onboarding-client.tsx"
)
_LEGACY_WIZARD_DIR = _REPO / "web" / "src" / "app" / "[locale]" / "(main)" / "wizard"


def test_legacy_wizard_directory_is_gone() -> None:
    """The 909-line wizard-client must be deleted (MT-290..295)."""
    assert not _LEGACY_WIZARD_DIR.exists(), (
        "MT-97 closure: the 5-step wizard must remain ripped"
    )


def test_onboarding_client_persists_draft_under_versioned_key() -> None:
    """MT-298: the autosave key must be ``hireex.onboarding.v1.<userId>``."""
    src = _ONBOARDING_CLIENT.read_text(encoding="utf-8")
    assert "hireex.onboarding.v1." in src, (
        "MT-97 / MT-298: localStorage checkpoint key missing"
    )
    assert "TTL_MS" in src or "24 *" in src, (
        "MT-97 / MT-298: 24h TTL must remain on the autosaved draft"
    )


def test_onboarding_client_clears_draft_on_finalize_success() -> None:
    """The draft must be wiped after a successful finalize call."""
    src = _ONBOARDING_CLIENT.read_text(encoding="utf-8")
    assert "removeItem(sk)" in src, (
        "MT-298: onSuccess of finalize must clear the persisted draft"
    )
