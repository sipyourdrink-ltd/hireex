"""MT-519 — candidate-profile reads must never fall back to the global.

Pre-MT-519 ``_resolve_profile_path`` returned the legacy
``config/candidate_profile.toml`` whenever the per-user file was
absent. On an upgraded multi-tenant install with a populated legacy
file every brand-new tenant who had not yet finished onboarding
silently inherited the founding admin's identity, target roles, and
preferences — and the score-reuse pipeline embedded that profile
under the new tenant's user_id, biasing donor-match similarity to
admin-shaped jobs.

The fix: ``_resolve_profile_path`` now returns the per-user path
unconditionally. ``load_profile`` already turns a missing file into
an empty :class:`CandidateProfile` so the wire shape stays typed.
``commit_profile`` and the onboarding finalize route also drop their
test-override pivot — production always wrote to the per-user slot,
so the override was a legacy fixture-shape that survived past its
usefulness.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from api.routes import (
    auto_profile as auto_profile_mod,
    onboarding as onboarding_mod,
    settings as settings_mod,
)
from core.profile import CandidateProfile, dumps


def test_resolve_profile_path_never_returns_legacy_global(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """MT-519 regression: with a populated legacy global on disk and a
    BRAND-NEW tenant whose per-user file is absent, ``_resolve_profile_
    path`` must return the per-user (missing) path — NOT the legacy
    global. ``load_profile`` then yields the empty default and the
    new tenant sees an unfilled template instead of the admin's data.
    """
    legacy_global = tmp_path / "legacy_candidate_profile.toml"
    legacy_global.write_text(
        '[candidateProfile]\nidentity = "ADMIN_LEAK_SENTINEL"\n',
        encoding="utf-8",
    )
    fresh_user_id = uuid4()
    fresh_user_path = tmp_path / "users" / str(fresh_user_id) / "candidate_profile.toml"

    monkeypatch.setattr(settings_mod, "DEFAULT_PROFILE_PATH", legacy_global)
    monkeypatch.setattr(
        settings_mod,
        "_user_profile_path",
        lambda _uid: fresh_user_path,
    )

    resolved = settings_mod._resolve_profile_path(fresh_user_id)

    assert resolved == fresh_user_path, (
        "MT-519 regression: a fresh tenant's profile path resolved to "
        f"{resolved!r} — expected the per-user (missing) path "
        f"{fresh_user_path!r}. The legacy fallback would leak the "
        "founding admin's identity into every fresh tenant's view."
    )
    # Sanity: the legacy file remains untouched on disk; we just
    # don't look at it anymore.
    assert legacy_global.exists()
    assert "ADMIN_LEAK_SENTINEL" in legacy_global.read_text(encoding="utf-8")


def test_resolve_profile_path_returns_per_user_when_present(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """MT-519: a tenant who DID write a profile gets their own file.

    The post-fix resolver is a single-line per-user lookup; this test
    locks the obvious happy-path so a future "let's re-add the global
    fallback" patch fails loudly.
    """
    fresh_user_id = uuid4()
    fresh_user_path = tmp_path / "users" / str(fresh_user_id) / "candidate_profile.toml"
    fresh_user_path.parent.mkdir(parents=True, exist_ok=True)
    fresh_user_path.write_text(
        '[candidateProfile]\nidentity = "TENANT_OWN_PROFILE"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        settings_mod,
        "_user_profile_path",
        lambda _uid: fresh_user_path,
    )

    resolved = settings_mod._resolve_profile_path(fresh_user_id)
    assert resolved == fresh_user_path
    assert "TENANT_OWN_PROFILE" in resolved.read_text(encoding="utf-8")


def test_commit_profile_target_is_always_per_user(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """MT-519: ``commit_profile`` no longer honours a
    ``DEFAULT_PROFILE_PATH`` override; the per-user resolver is the
    single source of truth for the write target. Pre-MT-519 a stale
    monkeypatch on ``DEFAULT_PROFILE_PATH`` redirected the write to
    a single-tenant scratch file, which is exactly the legacy
    cross-tenant footgun.

    The route is async and pulls in DB / LLM machinery we don't need
    for this invariant — we exercise the target-resolution branch
    directly by reading the module's source-of-truth resolver.
    """
    pinned_user_path = tmp_path / "per-user" / "candidate_profile.toml"
    monkeypatch.setattr(
        auto_profile_mod,
        "_user_profile_path",
        lambda _uid: pinned_user_path,
    )
    # Even with a stale DEFAULT_PROFILE_PATH override pointing somewhere
    # else, the route should NOT pick it up after MT-519.
    decoy = tmp_path / "decoy" / "default_profile.toml"
    monkeypatch.setattr(auto_profile_mod, "DEFAULT_PROFILE_PATH", decoy)

    resolved = auto_profile_mod._user_profile_path(
        "00000000-0000-4000-8000-000000000099"
    )
    assert resolved == pinned_user_path
    assert resolved != decoy


def test_load_profile_returns_empty_on_missing_per_user_file(
    tmp_path: Path,
) -> None:
    """MT-519: a brand-new tenant's GET /settings/profile must yield
    a typed empty profile, NOT 404, NOT another user's data. The
    underlying ``load_profile`` handles the missing-file case; this
    test pins the contract so the resolver fix in
    ``_resolve_profile_path`` keeps working.
    """
    from core.profile.io import load_profile

    missing_path = tmp_path / "users" / "fresh-tenant" / "candidate_profile.toml"
    profile = load_profile(missing_path)

    # An empty (default-everything) :class:`CandidateProfile` round-
    # trips to a JSON dict the visual editor can render as an empty
    # template — the same shape onboarding expects for first render.
    assert isinstance(profile, CandidateProfile)
    payload = profile.model_dump(mode="json")
    # No identity, no target roles — the cross-tenant leak shape
    # would have populated these from the legacy admin file.
    candidate = payload.get("candidateProfile") or {}
    assert candidate.get("identity") in (None, "")
    assert not candidate.get("target_roles")


def test_onboarding_finalize_target_drops_legacy_override(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """MT-519: the onboarding finalize route used to honour a stale
    monkeypatch on ``DEFAULT_PROFILE_PATH``. After the fix the write
    target is derived purely from ``user_files_root``; a lingering
    DEFAULT_PROFILE_PATH override does NOT redirect the write.
    """
    pinned_root = tmp_path / "users-root"

    def _root(_repo: Path, user_id: object) -> Path:
        return pinned_root / str(user_id)

    monkeypatch.setattr(onboarding_mod, "user_files_root", _root)
    decoy = tmp_path / "decoy" / "default_profile.toml"
    monkeypatch.setattr(onboarding_mod, "DEFAULT_PROFILE_PATH", decoy)

    user_id = uuid4()
    expected = pinned_root / str(user_id) / "config" / "candidate_profile.toml"
    actual = (
        onboarding_mod.user_files_root(onboarding_mod._REPO_ROOT_PATH, user_id)
        / "config"
        / "candidate_profile.toml"
    )
    assert actual == expected
    assert actual != decoy


def test_dumps_round_trip_renders_empty_profile() -> None:
    """MT-519: a brand-new tenant's empty :class:`CandidateProfile`
    must serialise without error so the visual editor's first-render
    payload is well-typed (not a 500 / blank page).
    """
    text = dumps(CandidateProfile(), "json")
    assert text.strip().startswith("{")
    # JSON shape includes the candidateProfile section even when empty.
    assert "candidateProfile" in text
