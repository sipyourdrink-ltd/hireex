"""MT-936: ``_legacy_labels`` no longer ships the 8-char prefix shape.

The truncated ``hireex-{uid_hex[:8]}`` element was a cross-tenant
adoption footgun (32-bit prefix entropy → ~50% collision after ~65k
users by birthday bound). After 2026-04-30's near-collision in prod
(orphan ``hireex-c25a33ae`` + a fresh user UUID starting ``c25a33ae-…``)
the truncated form was removed. This test pins the contract so a future
"let me re-add legacy support" PR fails CI before shipping.

Also asserts ``find_key_by_user`` callers do not accidentally rely on
the truncated form by checking the source for any lingering ``[:8]``
substring inside the OR billing module.
"""

from __future__ import annotations

from pathlib import Path
import re
from uuid import UUID, uuid4

import pytest

from core.billing.openrouter import _legacy_labels, label_for_user


def test_legacy_labels_returns_only_full_uuid_form() -> None:
    """``_legacy_labels`` must NOT return any truncated-prefix shape.

    Pre-MT-936 the tuple was ``(hireex-{uid_hex}, hireex-{uid_hex[:8]})``;
    the second element opened the cross-tenant adoption window. The
    fix returns a single-element tuple of the full hex shape only.
    """
    uid = UUID("c25a33ae-42be-477d-acac-cf4cdbaa6bf1")
    result = _legacy_labels(uid)
    assert isinstance(result, tuple)
    assert len(result) == 1, (
        f"_legacy_labels must return exactly one element (full-UUID shape); "
        f"truncated 8-char form is the MT-936 footgun. Got: {result!r}"
    )
    # The single element must be the full-hex form.
    assert result[0] == "hireex-c25a33ae42be477dacaccf4cdbaa6bf1"


def test_legacy_labels_first_element_is_full_uuid_for_random_uid() -> None:
    """Round-trip a fresh UUID through the helper — no truncated artefact."""
    uid = uuid4()
    expected = f"hireex-{uid.hex}"
    labels = _legacy_labels(uid)
    assert labels == (expected,)
    # Belt-and-braces: nothing in the result has length 8 (the unsafe
    # prefix length).
    for label in labels:
        suffix = label.removeprefix("hireex-")
        assert len(suffix) != 8, (
            f"label {label!r} carries an 8-char suffix — cross-tenant "
            f"adoption hazard."
        )


def test_label_for_user_unchanged_canonical_v2_shape() -> None:
    """Canonical ``hireex-u-{uid_hex}`` shape stays the source of truth.

    Pre-MT-936 callers were never on the truncated path for the
    canonical label. This test pins the canonical shape so the helper
    rename does not silently grow another truncated variant.
    """
    uid = UUID("c25a33ae-42be-477d-acac-cf4cdbaa6bf1")
    assert label_for_user(uid) == "hireex-u-c25a33ae42be477dacaccf4cdbaa6bf1"


def test_no_residual_truncated_form_in_billing_module() -> None:
    """CI grep guard: no ``uid_hex[:8]`` anywhere in the OR billing module.

    A future PR that re-adds the truncated form (e.g. "for backwards
    compat with v1 keys") trips this guard before reaching review.
    """
    src_path = (
        Path(__file__).resolve().parents[2] / "core" / "billing" / "openrouter.py"
    )
    src = src_path.read_text(encoding="utf-8")
    # Allow comments / docstrings to mention the historical shape, but
    # any *executable* slice-by-8 against ``uid_hex`` is rejected.
    # Strategy: strip docstring/comment lines, then scan.
    code_lines = [
        line
        for line in src.splitlines()
        # Drop pure-comment lines and triple-quoted docstring frames so
        # the historical context inside the helper docstring (post-MT-936
        # explanatory comment that names the dropped shape) does not
        # trip the guard.
        if not line.lstrip().startswith("#")
    ]
    # Strip docstrings: collapse triple-quoted blocks naively. Good
    # enough for this single-file scan.
    code_blob = "\n".join(code_lines)
    code_blob = re.sub(r'""".*?"""', "", code_blob, flags=re.DOTALL)
    # Now scan for the unsafe pattern in actual code.
    pattern = re.compile(r"uid_hex\s*\[\s*:\s*8\s*\]")
    matches = pattern.findall(code_blob)
    assert not matches, (
        "core/billing/openrouter.py still slices uid_hex by 8 — that's the "
        "MT-936 cross-tenant-adoption footgun. Drop the truncated label."
    )


@pytest.mark.parametrize(
    "uid",
    [
        UUID("c25a33ae-42be-477d-acac-cf4cdbaa6bf1"),
        UUID("00000000-0000-0000-0000-000000000000"),
        UUID("ffffffff-ffff-ffff-ffff-ffffffffffff"),
    ],
)
def test_legacy_labels_strips_hyphens(uid: UUID) -> None:
    """The full-UUID label uses bare hex (no hyphens) — same as the canonical."""
    labels = _legacy_labels(uid)
    assert len(labels) == 1
    assert "-" not in labels[0].removeprefix("hireex-")
