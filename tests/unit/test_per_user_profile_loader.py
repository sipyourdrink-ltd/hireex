"""Unit tests for the per-user candidate-profile loader.

Wave 0 (MT-01) introduced the loader on top of ``functools.lru_cache``.
MT-03 swapped the cache for ``cachetools.TTLCache`` and renamed the
test-only seam to :func:`core.config._clear_user_caches`. The behaviour
asserted here is unchanged — only the cache-clearing call changed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.config import (
    _PROFILE_CACHE,
    CandidateProfile,
    _clear_user_caches,
    _slugify_user,
    get_candidate_profile,
    get_candidate_profile_for_user,
)


def test_slugify_preserves_email_chars() -> None:
    """Email punctuation survives so ``user@host.tld.toml`` resolves directly."""
    assert _slugify_user("a.b+x@y.com") == "a.b+x@y.com"
    assert _slugify_user("evil/path\\..") == "evil_path_.."
    # Trailing whitespace is stripped before slugification.
    assert _slugify_user("  user@example.com  ") == "user@example.com"


def test_loader_falls_back_to_global() -> None:
    """When ``config/profiles/{slug}.toml`` is absent, the global profile loads."""
    _clear_user_caches()
    profile = get_candidate_profile_for_user("nobody-no-such-user@example.com")
    assert isinstance(profile, CandidateProfile)


def test_loader_uses_per_user_file_when_present(tmp_path: Path) -> None:
    """A per-user TOML on disk is loaded in preference to the global file."""
    # Drop a per-user TOML next to the real global profile so the loader's
    # config-dir resolution (resolve up from core/config.py) finds it.
    cfg_dir = Path(__file__).resolve().parent.parent.parent / "config" / "profiles"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    user_id = "test+mt01@example.com"
    user_file = cfg_dir / f"{user_id}.toml"
    user_file.write_text(
        '[candidateProfile]\nsummary = "MT01-PER-USER-MARKER"\n',
        encoding="utf-8",
    )

    try:
        _clear_user_caches()
        profile = get_candidate_profile_for_user(user_id)
        assert profile.candidateProfile.get("summary") == "MT01-PER-USER-MARKER"
    finally:
        # Best-effort cleanup so the test is hermetic across runs.
        if user_file.exists():
            user_file.unlink()
        _clear_user_caches()


def test_loader_cache_isolates_users() -> None:
    """Different ``user_id`` values produce distinct cache entries."""
    _clear_user_caches()
    a = get_candidate_profile_for_user("alpha@example.com")
    b = get_candidate_profile_for_user("beta@example.com")
    # Both fall back to the global profile so their TOML payloads are
    # equal — but the two return values must be the same instance kind
    # (CandidateProfile) and the cache must hold both keys.
    assert isinstance(a, CandidateProfile)
    assert isinstance(b, CandidateProfile)
    assert len(_PROFILE_CACHE) >= 2


def test_global_loader_still_works() -> None:
    """``get_candidate_profile`` keeps loading the global TOML untouched."""
    _clear_user_caches()
    with pytest.warns(DeprecationWarning):
        profile = get_candidate_profile()
    assert isinstance(profile, CandidateProfile)
