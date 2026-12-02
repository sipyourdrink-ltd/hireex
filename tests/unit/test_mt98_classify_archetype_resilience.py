"""MT-98 — onboarding client uses ``Promise.allSettled`` for parse + classify.

The legacy ``Promise.all`` rejected the whole flow when the classifier
threw 415/422 — even though ``auto_profile`` had succeeded. The fix
runs both calls under ``Promise.allSettled`` and treats the outcomes
independently: a profile failure routes the user to the in-place
paste-text fallback (MT-296), and a classifier failure degrades to
``archetype: null`` without touching the profile result.
"""

from __future__ import annotations

from pathlib import Path

_ONBOARDING_CLIENT = (
    Path(__file__).resolve().parents[2]
    / "web"
    / "src"
    / "app"
    / "[locale]"
    / "(main)"
    / "onboarding"
    / "_components"
    / "onboarding-client.tsx"
)


def test_parse_mut_uses_promise_all_settled() -> None:
    """The ``parseMut.mutationFn`` must call ``Promise.allSettled``."""
    src = _ONBOARDING_CLIENT.read_text(encoding="utf-8")
    assert "Promise.allSettled" in src, (
        "MT-98: parse + classify must run under ``Promise.allSettled``"
    )
    # And the legacy ``Promise.all([`` two-line form must not regress.
    assert "Promise.all([\n      autoProfile" not in src, (
        "MT-98: ``Promise.all`` would unwind a good profile parse on a "
        "classifier blip — must remain ``Promise.allSettled``"
    )


def test_classify_failure_does_not_throw() -> None:
    """A rejected classifier settled-result must not bubble up.

    The fixed shape: ``classifySettled.status === 'fulfilled' ? .archetype
    : null``. We grep for the conditional.
    """
    src = _ONBOARDING_CLIENT.read_text(encoding="utf-8")
    assert 'classifySettled.status === "fulfilled"' in src, (
        "MT-98: classifier failure must degrade to ``archetype: null``, not throw"
    )


def test_extract_failure_routes_to_paste_fallback() -> None:
    """A profile-side 422 must mount the ``ExtractFailure`` panel."""
    src = _ONBOARDING_CLIENT.read_text(encoding="utf-8")
    assert "extract_failure" in src, (
        "MT-98 + MT-296: 422 path must route to in-place paste fallback"
    )
    assert "isExtractFailure" in src, (
        "MT-98: extract failure detection must remain in onError handler"
    )
