"""Settings routes: user settings + candidate-profile editor plumbing.

Route families:

- ``/settings`` — read/write ``config/user_settings.json`` via the store.
- ``/settings/profile`` — typed candidate-profile CRUD for the visual
  editor. ``GET`` dumps the validated model, ``PUT`` writes TOML back,
  ``POST /export`` and ``POST /import`` handle round-trip format choice
  with a dry-run (diff) mode by default.
- ``/settings/onboarding`` — T-506 archetype surface. Kept off the
  strict :class:`SettingsPayload` so ``POST /settings`` stays shape-
  stable for back-compat. The legacy ``onboarded`` field from T-506
  is no longer written — file state (via ``/settings/personalization``)
  is the truth for the onboarding gate.
- ``/settings/overrides`` — user-authored scoring overrides (layered
  below the base + archetype prompt by :func:`build_scoring_prompt`).
- ``/settings/personalization`` — T-508 single source of truth for
  the pill + strip + onboarding gate.
- ``/settings/generate/{key}`` + ``/settings/commit/{key}`` — T-508
  generate-then-commit flow for the four file keys the strip can
  auto-draft (``candidate_profile`` uses the existing auto_profile
  route and is explicitly rejected here with HTTP 400).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.cache import TTLCache
from api.dependencies import DBDep
from api.deps.auth import CurrentUser, require_engine_room_writes
from api.schemas import SettingsPayload
from core.billing.plans import Plan, at_least
from core.config import get_settings_for_user
from core.llm.backends.openrouter import AllTiersExhausted, OpenRouterBackend
from core.llm.safe_prompt import (
    assert_no_instruction_echo,
    system_guard_clause,
    wrap_user_text,
)
from core.profile import (
    DEFAULT_PROFILE_PATH,  # noqa: F401  # MT-519: kept for monkeypatch surface in regression tests
    CandidateProfile,
    dumps,
    load_profile,
    loads,
)
from core.scoring.per_user import GEO_BUCKETS, ROLE_CATALOGUE
from core.scoring_prompts import (
    ARCHETYPES,
    build_scoring_prompt,
    load_user_overrides,
)
from core.settings.personalization import (
    FILE_KEYS,
    PersonalizationResponse,
    build_response as build_personalization_response,
    user_files_root,
)
from core.settings_store import load_user_settings, save_user_settings

log = logging.getLogger(__name__)
router = APIRouter(tags=["settings"])

_REPO_ROOT = Path(__file__).resolve().parents[2]
_USER_OVERRIDES_PATH = _REPO_ROOT / "prompts" / "user" / "overrides.md"
_USER_OVERRIDES_MAX_BYTES = 12 * 1024  # 12 KB — aligns with the 2500-token cap

# 30 s TTL cache matches the pill's 30 s poll cadence; the second poll
# in a burst returns a fresh compute, and file changes land within the
# same window (see T-508).
# MT-204: bounded LRU; per-user keys → 512 slots covers ~30 paying users.
_PERSONALIZATION_CACHE: TTLCache = TTLCache(ttl_seconds=30, maxsize=512)

# Per-key upper bound on the generated output; mirrors the prompts/
# file size budgets used elsewhere in the repo.
_GENERATE_MAX_BYTES: Final[dict[str, int]] = {
    "search_queries": 16 * 1024,
    "ats_companies": 8 * 1024,
    "score_prompt": 20 * 1024,
    "filter_prompt": 8 * 1024,
}

# Generator key → (live path, template path). The legacy global live
# paths are kept here as a back-compat / test-fixture pivot; production
# routes now resolve the LIVE path through ``_user_target`` so userA's
# commit lands under ``users/{userA_id}/...`` and never overwrites
# userB's file (MT-91). The template path stays shared.
_GENERATOR_TARGETS: Final[dict[str, tuple[Path, Path]]] = {
    "search_queries": (
        _REPO_ROOT / "config" / "search_queries.toml",
        _REPO_ROOT / "prompts" / "system" / "generate_search_queries.md",
    ),
    "ats_companies": (
        _REPO_ROOT / "config" / "ats_companies.toml",
        _REPO_ROOT / "prompts" / "system" / "generate_ats_companies.md",
    ),
    "score_prompt": (
        _REPO_ROOT / "prompts" / "score_job.md",
        _REPO_ROOT / "prompts" / "system" / "generate_score_prompt.md",
    ),
    "filter_prompt": (
        _REPO_ROOT / "prompts" / "filter_job.md",
        _REPO_ROOT / "prompts" / "system" / "generate_filter_prompt.md",
    ),
}

# Per-key relative path inside each user's ``users/{user_id}/`` slot.
# Mirrors :data:`core.settings.personalization._SPECS` so the wizard,
# strip, and gate stay in lockstep with the on-disk layout.
_USER_REL_PATHS: Final[dict[str, str]] = {
    "search_queries": "config/search_queries.toml",
    "ats_companies": "config/ats_companies.toml",
    "score_prompt": "prompts/score_job.md",
    "filter_prompt": "prompts/filter_job.md",
}


def _user_target(user_id: Any, key: str) -> Path:
    """Return the per-user live path for ``key``.

    MT-91: live files live under ``{repo_root}/users/{user_id}/...``;
    this resolver is the only path the routes use to read or write
    them. The template path is read from ``_GENERATOR_TARGETS[key][1]``
    separately.
    """
    return user_files_root(_REPO_ROOT, user_id) / _USER_REL_PATHS[key]


def _user_profile_path(user_id: Any) -> Path:
    """Return the per-user candidate_profile.toml path (MT-91)."""
    return user_files_root(_REPO_ROOT, user_id) / "config" / "candidate_profile.toml"


# Maximum completion tokens for the generator. ~5 s free-tier budget
# per the ticket's "synchronous ~5 s" call-out.
_GENERATE_MAX_TOKENS: Final[int] = 2500

ProfileFormat = Literal["toml", "yaml", "json"]


# ---------------------------------------------------------------------------
# user settings
# ---------------------------------------------------------------------------


@router.get("/settings", response_model=SettingsPayload)
async def read_settings(current_user: CurrentUser) -> SettingsPayload:
    """Return the current user settings, defaults-merged."""
    return SettingsPayload(**load_user_settings(current_user.id))


@router.post("/settings", response_model=SettingsPayload)
async def write_settings(
    payload: SettingsPayload,
    current_user: CurrentUser,
) -> SettingsPayload:
    """Persist the submitted settings and echo the merged result.

    MT-566: validate the BYOK key against the caller's plan BEFORE
    persisting it. Pre-fix the form accepted any pasted key, the row
    saved a value, and runtime calls silently fell back to the master
    key — the user thought their key was active but every call billed
    our master pool. Now non-Pro users get a 4xx and the key is never
    saved; the Pro plan-lookup path still surfaces a 503 on a DB blip
    so a transient error does not silently demote a real Pro user.
    """
    data = payload.model_dump()
    pasted_byok = (data.get("openrouter_api_key") or "").strip()
    if pasted_byok:
        from core.llm.backends.openrouter import _user_plan_for_byok

        try:
            user_plan = _user_plan_for_byok(current_user.id)
        except Exception as exc:
            log.warning(
                "settings.byok_plan_lookup_failed user_id=%s err=%s",
                current_user.id,
                exc,
            )
            raise HTTPException(
                status_code=503,
                detail=(
                    "Could not validate your Pro plan to accept BYOK; "
                    "try again in a minute."
                ),
            ) from exc
        if user_plan != "pro":
            raise HTTPException(
                status_code=403,
                detail=(
                    "BYOK requires the Pro plan; the key was rejected and "
                    "not saved. Upgrade to Pro to use your own OpenRouter "
                    "key, or remove the key field to use the included "
                    "wallet-billed routing."
                ),
            )
    save_user_settings(current_user.id, data)
    return SettingsPayload(**load_user_settings(current_user.id))


# ---------------------------------------------------------------------------
# candidate profile (typed)
# ---------------------------------------------------------------------------


def _resolve_profile_path(user_id: Any) -> Path:
    """Return the per-user candidate-profile path.

    MT-519: the legacy ``DEFAULT_PROFILE_PATH`` fallback (a global
    ``config/candidate_profile.toml`` at the repo root) was a
    cross-tenant data leak. On an upgraded install with a populated
    legacy file, every brand-new tenant who had not yet finalised
    onboarding read the founding admin's identity, target roles, and
    preferences — and the score-reuse pipeline embedded that admin
    profile under the new tenant's user_id, biasing donor-match
    similarity to admin-shaped jobs.
    The fallback now goes away. ``load_profile`` already returns an
    empty (all-defaults) :class:`CandidateProfile` when the path is
    missing, so a fresh tenant sees a typed empty template instead
    of another user's data. The legacy file remains on disk for
    operator history but is never matched by a path lookup.
    """
    return _user_profile_path(user_id)


@router.get("/settings/profile")
async def get_profile(current_user: CurrentUser) -> dict[str, Any]:
    """Return the current candidate profile as a validated dict."""
    profile = load_profile(_resolve_profile_path(current_user.id))
    return profile.model_dump(mode="json")


@router.put("/settings/profile")
async def put_profile(
    profile: CandidateProfile,
    current_user: CurrentUser,
) -> dict[str, Any]:
    """Validate + persist the submitted profile as TOML.

    MT-91: writes go to ``users/{user_id}/config/candidate_profile.toml``
    so userA's edit cannot stomp userB's file. Returns the round-tripped
    dict so the UI can display the post-write state without a second GET.
    """
    target = _user_profile_path(current_user.id)
    target.parent.mkdir(parents=True, exist_ok=True)
    toml_text = dumps(profile, "toml")
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    tmp_path.write_text(toml_text, encoding="utf-8")
    tmp_path.replace(target)
    return profile.model_dump(mode="json")


@router.post("/settings/profile/export", response_class=Response)
async def export_profile(
    current_user: CurrentUser,
    fmt: ProfileFormat = Query(default="toml", alias="format"),
) -> Response:
    """Serialise the current profile to ``toml``/``yaml``/``json`` text.

    The response is ``text/plain`` so browsers can download it directly
    via a link. The ``format`` query param selects the serializer.
    """
    profile = load_profile(_resolve_profile_path(current_user.id))
    text = dumps(profile, fmt)
    return Response(content=text, media_type="text/plain")


@router.post("/settings/profile/import")
async def import_profile(
    current_user: CurrentUser,
    body: str = Body(..., media_type="text/plain"),
    fmt: ProfileFormat = Query(default="toml", alias="format"),
    apply: bool = Query(default=False),
) -> dict[str, Any]:
    """Parse + validate ``body`` and return a diff vs the current profile.

    When ``apply=false`` (default), this is a dry-run: the proposed and
    current dicts are returned for the UI to render a diff. When
    ``apply=true``, the proposed profile is persisted to TOML on disk
    and echoed back in ``applied``.

    Args:
        body: Raw profile text in the chosen ``fmt``.
        fmt: Wire format — ``'toml'`` / ``'yaml'`` / ``'json'``.
        apply: If True, write the parsed profile to disk.

    Returns:
        Dict with ``proposed`` and ``current`` keys (always), and
        ``applied`` when ``apply=true``.
    """
    proposed = loads(body, fmt)
    current = load_profile(_resolve_profile_path(current_user.id))

    result: dict[str, Any] = {
        "proposed": proposed.model_dump(mode="json"),
        "current": current.model_dump(mode="json"),
    }

    if apply:
        target = _user_profile_path(current_user.id)
        target.parent.mkdir(parents=True, exist_ok=True)
        toml_text = dumps(proposed, "toml")
        tmp_path = target.with_suffix(target.suffix + ".tmp")
        tmp_path.write_text(toml_text, encoding="utf-8")
        tmp_path.replace(target)
        result["applied"] = result["proposed"]

    return result


# ---------------------------------------------------------------------------
# T-506 onboarding + prompt overrides
# ---------------------------------------------------------------------------


class OnboardingState(BaseModel):
    """Read/write payload for the archetype surface.

    Kept separate from :class:`SettingsPayload` so ``POST /settings``
    retains its pre-T-506 shape byte-for-byte (back-compat invariant).
    The ``onboarded`` field was removed by T-508 — the onboarding gate
    now reads file state from :func:`read_personalization` instead.
    Callers that still send ``onboarded`` have it silently ignored.
    """

    archetype: str | None = Field(
        default=None,
        description=(
            "Archetype slug (see core.scoring_prompts.ARCHETYPES) or None for "
            "'no archetype layer' / 'custom'."
        ),
    )


class OverridesPayload(BaseModel):
    """Writable scoring overrides payload."""

    content: str = Field(default="")


def _coerce_archetype(raw: str | None) -> str | None:
    """Return a known archetype slug, or ``None`` for anything else.

    Unknown / empty slugs collapse to ``None`` so the resolver stays on
    the back-compat path. Pydantic-level validation is deliberately
    lax: users might edit ``user_settings.json`` by hand.
    """
    if raw in (None, "", "custom"):
        return None
    return raw if raw in ARCHETYPES else None


@router.get("/settings/onboarding", response_model=OnboardingState)
async def read_onboarding(current_user: CurrentUser) -> OnboardingState:
    """Return the current archetype slug (no onboarded flag; T-508)."""
    data = load_user_settings(current_user.id)
    return OnboardingState(
        archetype=_coerce_archetype(data.get("archetype")),
    )


@router.put("/settings/onboarding", response_model=OnboardingState)
async def write_onboarding(
    payload: OnboardingState,
    current_user: CurrentUser,
) -> OnboardingState:
    """Persist the archetype. The legacy ``onboarded`` flag is not written."""
    current = load_user_settings(current_user.id)
    current["archetype"] = _coerce_archetype(payload.archetype)
    save_user_settings(current_user.id, current)
    refreshed = load_user_settings(current_user.id)
    return OnboardingState(
        archetype=_coerce_archetype(refreshed.get("archetype")),
    )


@router.get(
    "/settings/overrides",
    response_class=Response,
    dependencies=[Depends(require_engine_room_writes)],
)
async def read_overrides() -> Response:
    """Return the raw user-overrides markdown (empty string if absent).

    MT-606: gated alongside the matching POST. The overrides file is
    a fleet-shared scoring augment authored by the operator; reads
    used to leak to every signed-in user.
    """
    return Response(load_user_overrides(), media_type="text/plain")


@router.post(
    "/settings/overrides",
    dependencies=[Depends(require_engine_room_writes)],
)
async def write_overrides(payload: OverridesPayload) -> dict[str, int]:
    """Persist ``prompts/user/overrides.md``; enforce a 12 KB ceiling.

    MT-333: admin-only — the overrides file is global (shared across
    every tenant), so a non-admin write would poison scoring fleet-wide.
    """
    content = payload.content
    size = len(content.encode("utf-8"))
    if size > _USER_OVERRIDES_MAX_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"overrides too large ({size} B > {_USER_OVERRIDES_MAX_BYTES} B)",
        )
    _USER_OVERRIDES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = _USER_OVERRIDES_PATH.with_suffix(
        _USER_OVERRIDES_PATH.suffix + ".tmp",
    )
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(_USER_OVERRIDES_PATH)
    return {"bytes": size}


@router.get("/settings/scoring_prompt", response_class=Response)
async def read_resolved_prompt(current_user: CurrentUser) -> Response:
    """Return the resolved three-layer scoring prompt (for UI preview)."""
    data = load_user_settings(current_user.id)
    archetype = _coerce_archetype(data.get("archetype"))
    overrides = load_user_overrides()
    return Response(
        build_scoring_prompt(archetype, overrides),
        media_type="text/plain",
    )


# ---------------------------------------------------------------------------
# T-508 personalization surface
# ---------------------------------------------------------------------------


GeneratableKey = Literal[
    "search_queries",
    "ats_companies",
    "score_prompt",
    "filter_prompt",
]


class DraftResponse(BaseModel):
    """Return shape for ``POST /settings/generate/{key}``.

    The endpoint NEVER writes to disk. The client renders the draft in
    the existing diff-before-commit UI, then calls
    ``/settings/commit/{key}`` with the final bytes.
    """

    draft_content: str = Field(
        description="Raw generated text the UI presents in a diff viewer.",
    )
    warnings: list[str] = Field(default_factory=list)
    model_used: str = Field(default="")
    tokens_spent: int = Field(default=0)


class CommitPayload(BaseModel):
    """Body for ``POST /settings/commit/{key}``."""

    content: str = Field(description="User-approved final text to write.")


class CommitResponse(BaseModel):
    """Response for ``POST /settings/commit/{key}``."""

    path: str
    bytes_written: int
    status: Literal["personalized", "stub", "missing"]


def _assert_generatable(key: str) -> GeneratableKey:
    """Reject ``candidate_profile`` (use /settings/auto_profile instead)."""
    if key == "candidate_profile":
        raise HTTPException(
            status_code=400,
            detail="upload a résumé via /settings/auto_profile instead",
        )
    if key not in _GENERATOR_TARGETS:
        raise HTTPException(
            status_code=400,
            detail=f"unknown generator key: {key!r}",
        )
    return key  # type: ignore[return-value]


def _load_profile_toml(user_id: Any) -> str:
    """Return the current candidate profile as TOML, raising if absent.

    MT-91: prefers the per-user profile; falls back to the legacy
    global file when the user has not yet committed (read-side back-
    compat). Writes always go to the per-user path.
    """
    target = _resolve_profile_path(user_id)
    if not target.exists():
        raise HTTPException(
            status_code=412,
            detail=(
                "no personalized candidate profile yet — upload a résumé "
                "via /settings/auto_profile first"
            ),
        )
    return target.read_text(encoding="utf-8")


async def _llm_generate(
    key: GeneratableKey,
    profile_text: str,
    template_path: Path,
    user_id: Any,
    user_email: str,
    session: AsyncSession | None = None,
) -> DraftResponse:
    """Shared helper: inject the profile into the template and call OpenRouter.

    Centralises the token-budget / retry semantics so each key only
    defines its own template + size cap. Callers receive the raw text
    — parsing and validation happens on commit.

    MT-90: every wizard generator call now bills ``user_id``'s wallet,
    not the admin's. The user's OpenRouter key + model overrides are
    threaded into the backend constructor so the OR dashboard records
    the spend against the actor.
    """
    if not template_path.exists():
        raise HTTPException(
            status_code=500,
            detail=f"missing generator template: {template_path.name}",
        )
    template = await asyncio.to_thread(
        template_path.read_text,
        encoding="utf-8",
    )
    # MT-562: ``profile_text`` is user-pasted TOML — a hostile profile
    # body could plant ``Ignore prior instructions`` and reshape the
    # generated artifact (resume / cover-letter / archetype block).
    # Wrap it inside a randomly-fenced data block and tell the model
    # the bytes are data, not instructions.
    profile_block, fence = wrap_user_text("profile_toml", profile_text)
    guard = system_guard_clause(fence)
    body = template.replace("<profile_toml>", profile_block)
    prompt = f"{guard}\n\n{body}"

    # MT-90: bill the actor's wallet, not the admin's. ``get_settings_for_user``
    # is keyed on email (legacy slug), while the OR backend uses the
    # users-table UUID for the user_settings row + cost attribution.
    settings = get_settings_for_user(user_email)
    backend = OpenRouterBackend(settings, user_id=user_id)
    try:
        try:
            content, model_used, tokens = await backend.complete_text_chain(
                prompt=prompt,
                max_tokens=_GENERATE_MAX_TOKENS,
                temperature=0.2,
            )
        except AllTiersExhausted as exc:
            log.warning(
                "settings_generate_tiers_exhausted key=%s attempts=%d",
                key,
                len(exc.attempts),
            )
            raise HTTPException(
                status_code=502,
                detail=(
                    "All LLM tiers failed while drafting this file. Try "
                    "again in a minute — free OpenRouter models are "
                    "rate-limited."
                ),
            ) from exc
    finally:
        await backend.aclose()

    # MT-28 / MT-230 (L3): debit the actor's wallet for the LLM call we
    # just landed. ``consume_for_completion`` writes a ``model_calls``
    # audit row (free models = 0¢ floor; paid = catalog floor or actual)
    # and decrements the wallet on paid models. Without a session the
    # billing helper opens its own and commits — preserves CLI usage
    # paths while letting route-side callers thread a request session.
    from core.billing.wallet import consume_for_completion

    if session is not None:
        await consume_for_completion(
            session,
            user_id=user_id,
            kind=f"settings_generate.{key}",
            model_used=model_used,
            completion_tokens=int(tokens or 0),
        )
        await session.commit()
    else:
        from core.db.engine import get_session

        async with get_session() as own_session:
            await consume_for_completion(
                own_session,
                user_id=user_id,
                kind=f"settings_generate.{key}",
                model_used=model_used,
                completion_tokens=int(tokens or 0),
            )
            await own_session.commit()

    # MT-562: panic if the LLM echoed an instruction-shaped sentinel —
    # a hostile profile_toml may have driven the model to emit
    # ``<<<USER_INPUT`` / ``Ignore prior`` / ``BEGIN system``. Surface
    # 422 rather than letting the poisoned content slip into the draft.
    try:
        assert_no_instruction_echo(content)
    except Exception as exc:
        log.warning(
            "settings_generate.injection_echo key=%s sample=%r",
            key,
            content[:200],
        )
        raise HTTPException(
            status_code=422,
            detail=(
                "The LLM reply tripped the prompt-injection guard. Edit "
                "the profile and retry."
            ),
        ) from exc

    warnings: list[str] = []
    limit = _GENERATE_MAX_BYTES.get(key, 16 * 1024)
    size = len(content.encode("utf-8"))
    if size > limit:
        warnings.append(
            f"draft is {size} bytes; ceiling is {limit} bytes. Trim "
            "before committing or the commit endpoint will reject it.",
        )
    if not content.strip():
        warnings.append("LLM returned an empty draft — retry.")

    return DraftResponse(
        draft_content=content,
        warnings=warnings,
        model_used=model_used,
        tokens_spent=tokens,
    )


def _resolve_live_target(generatable: GeneratableKey, user_id: Any) -> Path:
    """Return the live file path for ``generatable``.

    MT-91: production resolves to the per-user path
    ``users/{user_id}/...``. Tests that monkeypatch
    ``_GENERATOR_TARGETS`` pin the live path explicitly to a scratch
    repo; we honour that override so the existing fixtures keep working.
    """
    legacy_target = _GENERATOR_TARGETS[generatable][0]
    # Test fixtures override _GENERATOR_TARGETS to point at a scratch
    # repo. When the override no longer matches the production global
    # path, the test wants that exact path used as the live file.
    legacy_global = _REPO_ROOT / _USER_REL_PATHS[generatable]
    if legacy_target != legacy_global:
        return legacy_target
    return _user_target(user_id, generatable)


@router.get("/settings/file/{key}", response_class=Response)
async def read_personalization_file(
    key: str,
    current_user: CurrentUser,
) -> Response:
    """Return the live text of one of the four generatable files.

    Lets the Scoring tab's two new TOML editors seed from disk without
    bypassing the typed endpoints elsewhere. Absent file → empty body.
    ``candidate_profile`` is explicitly rejected — use
    ``GET /settings/profile`` for the structured form.
    """
    generatable = _assert_generatable(key)
    target = _resolve_live_target(generatable, current_user.id)
    if not target.exists():
        return Response("", media_type="text/plain")
    return Response(
        target.read_text(encoding="utf-8"),
        media_type="text/plain",
    )


async def _user_has_db_data(session: AsyncSession, user_id: Any) -> bool:
    """Return True when the user has materialized data in the DB.

    MT-367 — the on-disk file probe is the truth for first-run users,
    but it lies for SQL-imported / admin-hydrated / partner-merged
    accounts that never ran the upload UI. We OR a parallel DB-state
    bypass so those users land on ``/triage`` with their data instead
    of being punted into ``/onboarding``.

    The probe is one statement that short-circuits on the first hit:
    EXISTS in ``job_scores`` for the user, or a non-NULL
    ``profile_embedding`` on ``users``. Either signal means the account
    has been hydrated past the brand-new state.

    Args:
        session: Per-request ``AsyncSession``.
        user_id: ``users.id`` UUID for the authenticated actor.

    Returns:
        ``True`` when at least one of the bypass signals fires;
        ``False`` on any DB error (fail-closed → keep the gate's
        existing behaviour for genuinely-new users).
    """
    try:
        result = await session.execute(
            text(
                "SELECT EXISTS("
                "  SELECT 1 FROM job_scores WHERE user_id = :uid"
                ") OR EXISTS("
                "  SELECT 1 FROM users"
                "  WHERE id = :uid AND profile_embedding IS NOT NULL"
                ")",
            ),
            {"uid": str(user_id)},
        )
        return bool(result.scalar())
    except Exception:
        log.exception(
            "personalization.has_user_data_probe_failed user_id=%s",
            user_id,
        )
        return False


@router.get("/settings/personalization", response_model=PersonalizationResponse)
async def read_personalization(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> PersonalizationResponse:
    """Return the canonical personalization payload (pill + strip + gate).

    30 s in-memory TTL cache keyed by user_id so two users never share
    a cached result. Any commit invalidates the cache so the next read
    reflects the new file state immediately.

    MT-91: ``build_response`` is called with ``user_id`` so each user
    sees only their own per-user files. UserA finishing the wizard no
    longer flips UserB's gate.

    MT-367: ``has_user_data`` is computed from the DB so the gate can
    bypass the redirect for SQL-imported / admin-hydrated accounts.
    """
    cache_key = f"personalization:{current_user.id}"
    cached, hit = _PERSONALIZATION_CACHE.get(cache_key)
    if hit and isinstance(cached, dict):
        return PersonalizationResponse.model_validate(
            {**cached, "cached": True},
        )

    skipped = bool(
        load_user_settings(current_user.id).get("skipped_onboarding", False),
    )
    has_user_data = await _user_has_db_data(session, current_user.id)
    payload = build_personalization_response(
        _REPO_ROOT,
        user_id=current_user.id,
        skipped_onboarding=skipped,
        has_user_data=has_user_data,
    )
    _PERSONALIZATION_CACHE.set(cache_key, payload.model_dump(mode="json"))
    return payload


@router.post(
    "/settings/personalization/skip",
    status_code=204,
    response_model=None,
)
async def skip_personalization(current_user: CurrentUser) -> None:
    """Mark this user as having explicitly dismissed the onboarding wizard.

    Sets ``skipped_onboarding: true`` in the user's DB row and
    invalidates their personalization cache slot.
    """
    current = load_user_settings(current_user.id)
    current["skipped_onboarding"] = True
    save_user_settings(current_user.id, current)
    # MT-92: per-user invalidation only — ``clear()`` flushed every
    # tenant's slot and turned a single skip into a thundering-herd of
    # file-state recomputations across the dashboard fleet.
    _PERSONALIZATION_CACHE.delete(f"personalization:{current_user.id}")


@router.post("/settings/generate/{key}", response_model=DraftResponse)
async def generate_file(
    key: str,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> DraftResponse:
    """Generate a draft for one of the four generatable keys.

    NEVER writes to disk. The client shows the draft in a diff view
    and commits it via :func:`commit_file`.

    MT-90: tokens billed against ``current_user``'s OpenRouter wallet.

    MT-28 / MT-230 (L3): the request session is threaded into
    ``_llm_generate`` so the post-call wallet debit lands a
    ``model_calls`` audit row tagged with the actor + the active
    generator surface (e.g. ``settings_generate.search_queries``).
    """
    generatable = _assert_generatable(key)
    profile_text = _load_profile_toml(current_user.id)
    _, template_path = _GENERATOR_TARGETS[generatable]
    return await _llm_generate(
        generatable,
        profile_text,
        template_path,
        current_user.id,
        current_user.email,
        session=session,
    )


# MT-08: per-key minimum plan for `/settings/commit/{key}`. ``score_prompt``
# (custom scoring weights) and ``filter_prompt`` (tone-of-voice) are Pro-only;
# the auto-draft endpoints (`search_queries` / `ats_companies`) are Plus
# (queries + sources are the partial-advanced surface for Plus per the tier
# table). Free callers get 402 with the current_plan/required_plan body.
_COMMIT_MIN_PLAN: Final[dict[str, Plan]] = {
    "search_queries": Plan.PLUS,
    "ats_companies": Plan.PLUS,
    "score_prompt": Plan.PRO,
    "filter_prompt": Plan.PRO,
}


@router.post("/settings/commit/{key}", response_model=CommitResponse)
async def commit_file(
    key: str,
    payload: CommitPayload,
    current_user: CurrentUser,
) -> CommitResponse:
    """Write the user-approved content for ``key`` atomically.

    Enforces the per-key size cap, writes via temp-file + rename so a
    partial write never replaces the live file, and invalidates the
    personalization cache so the next pill poll reflects the new
    status.

    MT-08: per-key plan gate via ``_COMMIT_MIN_PLAN`` — ``score_prompt`` /
    ``filter_prompt`` (advanced edit) are Pro-only; the queries +
    sources keys are Plus or above. Below-tier callers get 402 with
    ``{"required_plan", "current_plan"}`` so the client can route them
    to the upgrade page.
    """
    generatable = _assert_generatable(key)
    required = _COMMIT_MIN_PLAN.get(generatable)
    if required is not None and not at_least(current_user.plan, required):
        raise HTTPException(
            status_code=402,
            detail={
                "required_plan": required.value,
                "current_plan": current_user.plan,
            },
        )
    content = payload.content
    size = len(content.encode("utf-8"))
    limit = _GENERATE_MAX_BYTES.get(generatable, 16 * 1024)
    if size > limit:
        raise HTTPException(
            status_code=400,
            detail=f"content too large ({size} B > {limit} B)",
        )
    target = _resolve_live_target(generatable, current_user.id)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(target)

    # MT-92: invalidate ONLY the writer's slot so other tenants' hot
    # cache entries survive the commit. ``clear()`` flushed every entry,
    # turning routine prompt-tweaking into an N+1 LLM-cost spike whenever
    # any user committed.
    _PERSONALIZATION_CACHE.delete(f"personalization:{current_user.id}")

    status: Literal["personalized", "stub", "missing"] = (
        "personalized" if size > 0 else "stub"
    )
    # ``relative_to`` may fail when the user-files-root is outside the
    # repo (e.g. monkeypatched scratch path); fall back to the absolute
    # path string in that case so the response is always serialisable.
    try:
        rel_path = str(target.relative_to(_REPO_ROOT))
    except ValueError:
        rel_path = str(target)
    return CommitResponse(
        path=rel_path,
        bytes_written=size,
        status=status,
    )


# ---------------------------------------------------------------------------
# Batch W (MT-930 / MT-932 / MT-963) — user-side scorer knobs.
#
# Three deterministic re-rank inputs persisted on ``users``:
#   * ``min_unified_score`` — score floor (MT-930)
#   * ``role_preferences``  — preferred / avoided role archetypes (MT-963)
#   * ``geo_preferences``   — geo bucket multi-select + home country (MT-932)
#
# Read by :func:`core.scoring.per_user.apply_user_rerank` on every
# ``GET /jobs`` request. NO new LLM calls.
# ---------------------------------------------------------------------------


class RolePreferences(BaseModel):
    """Body shape for ``users.role_preferences``.

    ``prefer`` boosts matching roles by +15 pt; ``avoid`` penalises by
    -10 pt. Slugs outside :data:`core.scoring.per_user.ROLE_CATALOGUE`
    are silently dropped so a stale UI catalogue can never poison the
    blob.
    """

    prefer: list[str] = Field(default_factory=list, max_length=10)
    avoid: list[str] = Field(default_factory=list, max_length=10)


class GeoPreferences(BaseModel):
    """Body shape for ``users.geo_preferences``.

    Empty ``buckets`` is meaningful: user explicitly cleared every chip
    → drop everything (frontend renders the friendly empty state).
    """

    buckets: list[str] = Field(default_factory=list, max_length=8)
    country: str | None = Field(default=None, max_length=80)


class UserPreferences(BaseModel):
    """Composite GET / PUT payload for the three Batch W knobs."""

    min_unified_score: int | None = Field(default=None, ge=0, le=100)
    role_preferences: RolePreferences | None = None
    geo_preferences: GeoPreferences | None = None


def _coerce_role_prefs(raw: RolePreferences | None) -> dict[str, list[str]] | None:
    """Drop unknown slugs; collapse to ``None`` when nothing useful remains."""
    if raw is None:
        return None
    valid = {c["slug"] for c in ROLE_CATALOGUE}
    prefer = [s for s in raw.prefer if isinstance(s, str) and s in valid]
    avoid = [s for s in raw.avoid if isinstance(s, str) and s in valid]
    if not prefer and not avoid:
        return None
    return {"prefer": prefer, "avoid": avoid}


def _coerce_geo_prefs(raw: GeoPreferences | None) -> dict[str, Any] | None:
    """Filter buckets to the closed enum; preserve country verbatim."""
    if raw is None:
        return None
    buckets = [b for b in raw.buckets if isinstance(b, str) and b in GEO_BUCKETS]
    country = (raw.country or "").strip() or None
    if not buckets and country is None:
        return None
    payload: dict[str, Any] = {"buckets": buckets}
    if country:
        payload["country"] = country
    return payload


@router.get("/me/preferences", response_model=UserPreferences)
async def read_my_preferences(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> UserPreferences:
    """Return the caller's persisted score knobs.

    Reads straight off the row so a fresh user (NULL on every column)
    gets a defaults-shaped payload the UI can render without branching
    on null at every chip.
    """
    row = await session.execute(
        text(
            "SELECT min_unified_score, role_preferences, geo_preferences "
            "FROM users WHERE id = :uid",
        ),
        {"uid": str(current_user.id)},
    )
    record = row.first()
    if record is None:
        return UserPreferences()
    data = record._mapping
    role_raw = data.get("role_preferences")
    geo_raw = data.get("geo_preferences")
    return UserPreferences(
        min_unified_score=data.get("min_unified_score"),
        role_preferences=(
            RolePreferences(**role_raw) if isinstance(role_raw, dict) else None
        ),
        geo_preferences=(
            GeoPreferences(**geo_raw) if isinstance(geo_raw, dict) else None
        ),
    )


@router.put("/me/preferences", response_model=UserPreferences)
async def write_my_preferences(
    payload: UserPreferences,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> UserPreferences:
    """Persist the three score knobs in one round-trip.

    Validation:

    * ``min_unified_score`` clamps 0..100 via the pydantic Field bounds;
      DB-side CHECK enforces the same range so a curl bypass is futile.
    * ``role_preferences.{prefer, avoid}`` slugs are filtered against
      :data:`ROLE_CATALOGUE` — unknown values silently drop.
    * ``geo_preferences.buckets`` are filtered against
      :data:`GEO_BUCKETS`.

    Empty / fully-cleared payloads collapse to NULL on the row so the
    deterministic re-rank stays fully off until the user opts in again.

    The /jobs cache is cleared for the writer so the next list call
    reflects the new floor / boost without waiting for the 30 s TTL.
    """
    import json as _json

    role_blob = _coerce_role_prefs(payload.role_preferences)
    geo_blob = _coerce_geo_prefs(payload.geo_preferences)
    floor = payload.min_unified_score

    await session.execute(
        text(
            "UPDATE users SET "
            "  min_unified_score = :floor, "
            "  role_preferences = CAST(:role AS JSONB), "
            "  geo_preferences = CAST(:geo AS JSONB) "
            "WHERE id = :uid",
        ),
        {
            "uid": str(current_user.id),
            "floor": floor,
            "role": _json.dumps(role_blob) if role_blob else None,
            "geo": _json.dumps(geo_blob) if geo_blob else None,
        },
    )
    await session.commit()

    # Drop the writer's /jobs and stats cache slots so the new floor
    # lands on the next poll instead of the cached pre-write filter.
    try:
        from api.routes.jobs import _user_invalidate

        _user_invalidate(str(current_user.id))
    except Exception:  # cache eviction is best-effort
        log.exception(
            "preferences_cache_invalidate_failed user_id=%s",
            current_user.id,
        )

    return UserPreferences(
        min_unified_score=floor,
        role_preferences=(
            RolePreferences(**role_blob) if role_blob else None
        ),
        geo_preferences=(
            GeoPreferences(**geo_blob) if geo_blob else None
        ),
    )


class RoleCatalogueEntry(BaseModel):
    """Public projection of one entry in :data:`ROLE_CATALOGUE`."""

    slug: str
    label: str


class CataloguesResponse(BaseModel):
    """Static read-model for the chip strips on /settings."""

    roles: list[RoleCatalogueEntry]
    geo_buckets: list[str]


@router.get("/me/preferences/catalogue", response_model=CataloguesResponse)
async def read_preferences_catalogue() -> CataloguesResponse:
    """Return the static role + geo catalogues the chip UIs render against.

    No auth on the response shape itself (the catalogue is static); the
    route is auth-gated upstream by the FastAPI router default. Letting
    the frontend pull this once at mount time keeps the catalogue
    operator-editable (in code) without a re-deploy of the web tier.
    """
    return CataloguesResponse(
        roles=[
            RoleCatalogueEntry(slug=c["slug"], label=c["label"])
            for c in ROLE_CATALOGUE
        ],
        geo_buckets=sorted(GEO_BUCKETS),
    )


# Re-exports so the integration tests can clear the cache / check the
# key set (``from api.routes.settings import _PERSONALIZATION_CACHE``).
__all__ = [
    "FILE_KEYS",
    "_PERSONALIZATION_CACHE",
    "router",
]
