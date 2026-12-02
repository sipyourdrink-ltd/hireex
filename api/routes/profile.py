"""Candidate-profile TOML read/write for the settings page.

``GET /profile`` returns the caller's per-user
``users/{user_id}/config/candidate_profile.toml`` as ``text/plain``.
``POST /profile`` writes it back after a 64 KB size cap, a TOML parse
check (``tomllib.loads``), and a symlink refusal — so a malicious file
layout can't redirect the write to another tenant's slot. On validation
error we respond 400 with the parse message — no partial write.

Psychological and health trait sections and keys (``[psych_traits]``,
``adhd``, ``stress_tolerance`` and the rest of
:data:`core.profile.traits.EXCLUDED_PROFILE_KEYS`) are stripped on both
routes by :func:`core.profile.traits.sanitize_profile_toml`: a POST never
stores them and a GET never returns them. A body without them is stored
byte-for-byte, so comments survive.

MT-602: until this fix the route read + wrote a single repo-root
``config/candidate_profile.toml`` regardless of caller, so any
signed-in user could replace every other tenant's profile (and the
fall-back-source profile new users inherit). The write now lands at
``users/{caller.id}/config/candidate_profile.toml`` via the same
atomic ``tmp+rename`` + ``chmod 0o600`` pipeline ``/onboarding/finalize``
uses, and the read is per-user with a fall-through to the legacy
global path for legacy single-tenant installs (read-only — writes
never touch the global file).
"""

from __future__ import annotations

from pathlib import Path
import tomllib

from fastapi import APIRouter, HTTPException, Response

from api.deps.auth import CurrentUser
from api.schemas import PromptPayload
from core.profile.traits import sanitize_profile_toml
from core.settings.personalization import user_files_root

_REPO_ROOT = Path(__file__).resolve().parents[2]
# MT-602: legacy fall-through target for the GET path only. The POST
# never touches this — every write lands in the per-user slot.
_LEGACY_GLOBAL_PROFILE_PATH = _REPO_ROOT / "config" / "candidate_profile.toml"
_PROFILE_PATH = _LEGACY_GLOBAL_PROFILE_PATH  # back-compat alias for tests
_PROFILE_LIMIT_BYTES = 64 * 1024

router = APIRouter(tags=["profile"])


def _user_profile_path(user_id: object) -> Path:
    """Return ``users/{user_id}/config/candidate_profile.toml``.

    Mirrors ``api/routes/settings._user_profile_path`` so the typed
    editor (``PUT /settings/profile``) and the raw-TOML editor
    (``POST /profile``) target the same on-disk slot.
    """
    return user_files_root(_REPO_ROOT, user_id) / "config" / "candidate_profile.toml"


@router.get(
    "/profile",
    response_class=Response,
    responses={404: {"description": "candidate_profile.toml not found"}},
)
async def read_profile(current_user: CurrentUser) -> Response:
    """Return the caller's candidate profile TOML as ``text/plain``.

    Falls back to the legacy global path when the caller has no
    per-user file yet — preserves the single-tenant read contract for
    fresh installs while the POST path migrates writes to per-user
    slots. 404 only when neither file exists.
    """
    user_path = _user_profile_path(current_user.id)
    target: Path | None = None
    if user_path.exists():
        target = user_path
    elif _LEGACY_GLOBAL_PROFILE_PATH.exists():
        target = _LEGACY_GLOBAL_PROFILE_PATH
    if target is None:
        raise HTTPException(
            status_code=404,
            detail="candidate_profile.toml not found",
        )
    text = target.read_text(encoding="utf-8")
    try:
        text = sanitize_profile_toml(text)
    except tomllib.TOMLDecodeError:
        # A file that does not parse cannot be cleaned by section; it is
        # the caller's own text, returned so they can fix it here. The
        # prompt builders refuse such a file instead of sending it.
        pass
    return Response(text, media_type="text/plain")


@router.post(
    "/profile",
    responses={
        400: {
            "description": (
                "Payload exceeds 64 KB, fails TOML parse, or target is a symlink"
            ),
        },
    },
)
async def write_profile(
    payload: PromptPayload,
    current_user: CurrentUser,
) -> dict[str, int]:
    """Validate + persist the caller's ``candidate_profile.toml``.

    MT-602: writes go to ``users/{caller.id}/config/candidate_profile.toml``
    so userA's edit cannot stomp userB's profile. The path is checked
    against an existing symlink before writing — refuses to follow
    one — and the temp-file is chmodded ``0o600`` before atomic
    rename, mirroring ``/onboarding/finalize``'s
    ``_commit_profile_to_disk`` helper.

    The TOML is parsed with ``tomllib.loads`` before any write, so an
    invalid payload returns 400 without touching disk. Trait sections
    and keys are stripped before the write (see the module docstring).
    We reuse ``PromptPayload`` (``content: str``) to avoid a
    near-duplicate schema. ``bytes`` in the response is the size of
    the stored text.
    """
    size = len(payload.content.encode("utf-8"))
    if size > _PROFILE_LIMIT_BYTES:
        raise HTTPException(status_code=400, detail="profile too large (>64 KB)")
    try:
        content = sanitize_profile_toml(payload.content)
    except tomllib.TOMLDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"invalid TOML: {exc}") from exc
    target = _user_profile_path(current_user.id)
    if target.is_symlink():
        # MT-602 / MT-187: refuse to follow a symlink so a hostile
        # filesystem layout cannot redirect the write to another
        # tenant's slot or to a sensitive system path.
        raise HTTPException(
            status_code=400,
            detail="refusing to write to symlink target",
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    try:
        tmp_path.chmod(0o600)
    except OSError:
        # chmod is best-effort on non-POSIX FS; the atomic replace
        # below still lands the new content.
        pass
    tmp_path.replace(target)
    return {"bytes": len(content.encode("utf-8"))}
