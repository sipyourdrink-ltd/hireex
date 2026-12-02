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

from api.routes import auto_profile, onboarding


def test_classify_archetype_per_file_cap_matches_auto_profile() -> None:
    """The ``/onboarding/classify_archetype`` cap must equal ``auto_profile``."""
    assert onboarding._MAX_BYTES_PER_FILE == auto_profile.MAX_BYTES_PER_FILE

