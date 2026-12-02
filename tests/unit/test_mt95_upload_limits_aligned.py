"""MT-95 — wizard / classify_archetype / auto_profile share one cap pair.

The drift bug: the onboarding dropzone hard-coded 5 MiB while
``auto_profile`` allowed 10 MiB. A 6 MiB PDF that ``auto_profile``
accepted made the parallel ``classify_archetype`` call (also 5 MiB) 413,
unwinding the whole ``Promise.allSettled``. RTF was supported by the
extractor but absent from the wizard's ACCEPT list. Three drift sources
collapse here.

The test reads the constants directly off the modules / the JSX file so
a future drift fails the test loudly, not at customer-upload time.
"""

from __future__ import annotations

from pathlib import Path
import re

from api.routes import auto_profile, onboarding

_DROPZONE = (
    Path(__file__).resolve().parents[2]
    / "web"
    / "src"
    / "app"
    / "[locale]"
    / "(main)"
    / "onboarding"
    / "_components"
    / "dropzone.tsx"
)


def test_classify_archetype_per_file_cap_matches_auto_profile() -> None:
    """The ``/onboarding/classify_archetype`` cap must equal ``auto_profile``."""
    assert onboarding._MAX_BYTES_PER_FILE == auto_profile.MAX_BYTES_PER_FILE


def test_dropzone_per_file_cap_matches_auto_profile() -> None:
    """The web dropzone constant must equal the backend per-file cap."""
    src = _DROPZONE.read_text(encoding="utf-8")
    match = re.search(r"const\s+MAX_BYTES\s*=\s*(\d+)\s*\*\s*1024\s*\*\s*1024", src)
    assert match is not None, "MAX_BYTES constant missing from dropzone.tsx"
    web_max_mib = int(match.group(1))
    backend_max_mib = auto_profile.MAX_BYTES_PER_FILE // (1024 * 1024)
    assert web_max_mib == backend_max_mib


def test_dropzone_total_cap_matches_auto_profile() -> None:
    """The web total cap must equal :data:`auto_profile.MAX_BYTES_TOTAL`."""
    src = _DROPZONE.read_text(encoding="utf-8")
    match = re.search(
        r"const\s+MAX_TOTAL_BYTES\s*=\s*(\d+)\s*\*\s*1024\s*\*\s*1024",
        src,
    )
    assert match is not None, "MAX_TOTAL_BYTES constant missing from dropzone.tsx"
    web_total_mib = int(match.group(1))
    backend_total_mib = auto_profile.MAX_BYTES_TOTAL // (1024 * 1024)
    assert web_total_mib == backend_total_mib


def test_dropzone_accept_includes_rtf() -> None:
    """RTF must be in the ACCEPT list — the extractor supports it natively."""
    src = _DROPZONE.read_text(encoding="utf-8")
    match = re.search(r'const\s+ACCEPT\s*=\s*"([^"]+)"', src)
    assert match is not None, "ACCEPT constant missing from dropzone.tsx"
    assert ".rtf" in match.group(1).lower()


def test_dropzone_no_silent_truncation_pattern() -> None:
    """``accepted.length = MAX_FILES`` (the silent-drop) must not regress.

    Comments may mention the legacy pattern; the executable statement
    itself must be gone, so we assert the assignment-form is absent
    while ignoring lines whose code begins with ``//``.
    """
    src = _DROPZONE.read_text(encoding="utf-8")
    code_lines = [
        line
        for line in src.splitlines()
        if not line.lstrip().startswith(("//", "*", "/*"))
    ]
    code_only = "\n".join(code_lines)
    assert "accepted.length = MAX_FILES" not in code_only, (
        "MT-95: dropzone must hard-reject files past MAX_FILES, not silently truncate"
    )
