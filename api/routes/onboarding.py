"""Onboarding wizard helpers (T-506, updated by T-508; MT-06 adds finalize).

Remaining LLM-adjacent routes the wizard calls from the browser:

- ``POST /onboarding/classify_archetype`` — run the lightweight archetype
  classifier over uploaded résumé text. Returns ``None`` on LLM failure
  so the wizard can still complete.
- ``POST /onboarding/classify_archetype_text`` — text-only variant.
- ``POST /onboarding/finalize`` (MT-06) — accept the user-approved
  ``CandidateProfile`` plus the two-question wizard answers
  (``location_scope``, ``location_targets``, ``work_mode``), persist the
  profile via the existing commit flow, stamp the answers onto
  ``user_settings.json`` and enqueue the first ingest+score run.

T-508 removed ``/onboarding/finish`` and ``/onboarding/reset``: the
onboarding gate now reads file state via ``/settings/personalization``
instead of a separate ``onboarded`` flag. The wizard still commits
profile / prompt / queries via the existing ``/settings/auto_profile``,
``/settings/commit_profile`` and new ``/settings/commit/{key}``
endpoints — no flag flip is required for the gate to let the user
back onto the dashboard.

These are additive routes — existing ``/settings/auto_profile`` and
``/settings/commit_profile`` shapes are untouched (DNB invariant).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import logging
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Request,
    UploadFile,
)
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser
from core.config import get_settings_for_user
from core.extractors import (
    ExtractionError,
    UnsupportedFileError,
    concat_with_limit,
    extract_text,
)
from core.i18n import locale_from_request, t as i18n_t
from core.llm.backends.openrouter import OpenRouterBackend
from core.profile import DEFAULT_PROFILE_PATH, CandidateProfile, dumps
from core.profile.archetype_classifier import classify_archetype
from core.scoring.reuse import recompute_user_embedding
from core.scoring_prompts import ARCHETYPES
from core.settings.personalization import user_files_root
from core.settings_store import load_user_settings, save_user_settings

log = logging.getLogger(__name__)
router = APIRouter(tags=["onboarding"])

# MT-908: fallback strong-reference set for fire-and-forget background
# tasks scheduled outside the api app lifespan (e.g. standalone unit-
# test clients). Production always uses ``request.app.state.bg_tasks``
# (wired in ``api/main.py``); this set is a defensive anchor for
# harnesses that mount the router without the lifespan, so a finalize
# call still survives the response without leaking the embedding
# recompute to the GC.
_STANDALONE_BG_TASKS: set[asyncio.Task[object]] = set()

# Shared multipart limits — mirror auto_profile's caps so the parallel
# ``Promise.allSettled`` from the onboarding client never half-fails on
# a file the profile route accepts. MT-95: bumped per-file from 5 → 10
# MiB to match :data:`api.routes.auto_profile.MAX_BYTES_PER_FILE`.
_MAX_FILES = 6
_MAX_BYTES_PER_FILE = 10 * 1024 * 1024

# MT-189: hard wall-clock cap on each extractor call (mirrors auto_profile).
_EXTRACT_TIMEOUT_S: float = 15.0


class ClassifyArchetypeTextRequest(BaseModel):
    """Raw-text fallback body for the classifier."""

    text: str = Field(default="")


def _default_known_archetypes() -> list[str]:
    """Return a fresh copy of the known archetype slugs."""
    return list(ARCHETYPES)


class ClassifyArchetypeResponse(BaseModel):
    """Response body for the archetype classifier.

    ``archetype`` is ``None`` on any LLM failure, so the wizard can
    continue without a forced choice.
    """

    archetype: str | None = Field(default=None)
    known_archetypes: list[str] = Field(default_factory=_default_known_archetypes)


@router.post(
    "/onboarding/classify_archetype",
    response_model=ClassifyArchetypeResponse,
)
async def classify_archetype_from_files(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_db)],
    files: Annotated[
        list[UploadFile] | None,
        File(description="Optional résumé / notes files"),
    ] = None,
) -> ClassifyArchetypeResponse:
    """Classify résumé uploads into an archetype slug.

    Mirrors the file-handling of ``/settings/auto_profile`` so the wizard
    can feed the exact same inputs. Errors are caught and turned into
    ``{"archetype": null}`` — never a 5xx — because a failed classifier
    must not block the wizard (T-506 acceptance).

    MT-90: classifier LLM call bills the actor's wallet, not the
    admin's, by passing ``current_user.id`` to the inner classifier.
    """
    if not files:
        raise HTTPException(status_code=422, detail="no files supplied")
    if len(files) > _MAX_FILES:
        raise HTTPException(
            status_code=422,
            detail=f"too many files: {len(files)} > {_MAX_FILES}",
        )

    chunks: list[tuple[str, str]] = []
    for index, upload in enumerate(files):
        label = f"file{index + 1}"
        raw = await upload.read()
        if len(raw) > _MAX_BYTES_PER_FILE:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"{upload.filename or label}: "
                    f"{len(raw)} bytes exceeds {_MAX_BYTES_PER_FILE}"
                ),
            )
        try:
            text = await asyncio.wait_for(
                asyncio.to_thread(
                    extract_text,
                    upload.filename or label,
                    raw,
                    mime=upload.content_type,
                ),
                timeout=_EXTRACT_TIMEOUT_S,
            )
        except TimeoutError as exc:
            log.warning(
                "onboarding.extract_timeout label=%s filename=%s",
                label,
                upload.filename,
            )
            raise HTTPException(
                status_code=422,
                detail=f"{upload.filename or label}: extraction_timeout",
            ) from exc
        except UnsupportedFileError as exc:
            raise HTTPException(status_code=415, detail=str(exc)) from exc
        except ExtractionError as exc:
            detail = str(exc)
            status_code = 413 if "decompression_bomb_blocked" in detail else 422
            raise HTTPException(status_code=status_code, detail=detail) from exc
        chunks.append((label, text))

    joined, _warnings = concat_with_limit(chunks)
    if not joined:
        return ClassifyArchetypeResponse(archetype=None)

    # MT-90: build the backend with the actor's settings + UUID so the
    # OR wallet attributes spend correctly. The classifier signature
    # accepts a pre-built backend; we own the close so a stuck call
    # cannot leak the HTTP client.
    # MT-28 / MT-230 (L3): pass ``session`` + ``user_id`` so the
    # classifier debits the actor's wallet on completion (was: master
    # key, no audit row).
    backend = OpenRouterBackend(
        get_settings_for_user(current_user.email),
        user_id=current_user.id,
    )
    try:
        archetype = await classify_archetype(
            joined,
            backend=backend,
            user_id=current_user.id,
            session=session,
        )
    finally:
        await backend.aclose()
    return ClassifyArchetypeResponse(archetype=archetype)


@router.post(
    "/onboarding/classify_archetype_text",
    response_model=ClassifyArchetypeResponse,
)
async def classify_archetype_text(
    body: ClassifyArchetypeTextRequest,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ClassifyArchetypeResponse:
    """Text-only variant of the classifier for the paste-résumé flow.

    MT-90: bills the actor's wallet (was admin's). Threads
    ``current_user.id`` into the OpenRouterBackend so the OR dashboard
    attributes spend correctly.

    MT-28 / MT-230 (L3): the classifier debits the actor's wallet via
    ``consume_for_completion`` on the same session so the
    ``model_calls`` audit row lands per call.
    """
    text = body.text.strip()
    if not text:
        return ClassifyArchetypeResponse(archetype=None)
    backend = OpenRouterBackend(
        get_settings_for_user(current_user.email),
        user_id=current_user.id,
    )
    try:
        archetype = await classify_archetype(
            text,
            backend=backend,
            user_id=current_user.id,
            session=session,
        )
    finally:
        await backend.aclose()
    return ClassifyArchetypeResponse(archetype=archetype)


# T-508: /onboarding/finish and /onboarding/reset deleted. The gate now
# reads file state via /settings/personalization — committing any one of
# the five files flips the gate off automatically; the wizard does not
# need to toggle a separate flag.


# ---------------------------------------------------------------------------
# MT-06 — POST /onboarding/finalize
# ---------------------------------------------------------------------------


# Closed enums so a typo on the client side is a 422 rather than silent
# corruption of the next ingest. Strings match the radio values rendered
# in the two-question wizard.
LocationScope = Literal[
    "city",
    "country",
    "continent",
    "remote",
    "worldwide",
    "selected_countries",
]
WorkMode = Literal["remote", "hybrid", "onsite", "any"]


class FinalizeRequest(BaseModel):
    """Body for ``POST /onboarding/finalize``.

    The two-question wizard's answers are simple closed enums; the
    profile is the validated draft from the parsed-review screen. The
    backend trusts the client to have applied the user's edits before
    submission — no diff against the previous profile.

    MT-187: ``location_targets`` is bounded server-side (max 50 entries,
    each ≤64 chars) so a malicious POST cannot smuggle a megabyte-long
    list past pydantic's free-form ``list[str]``. Strings are stripped
    of control chars in :meth:`_validate_targets` before persistence.
    """

    profile: CandidateProfile
    location_scope: LocationScope
    location_targets: list[str] | None = Field(
        default=None,
        max_length=50,
        description=(
            "ISO-3166-1 alpha-2 codes when scope='selected_countries'; "
            "the picked city/country/continent slug for the other scopes; "
            "ignored for 'remote' / 'worldwide'."
        ),
    )
    work_mode: WorkMode

    @classmethod
    def _scrub_target(cls, raw: str) -> str:
        """Strip control chars and bound a target to 64 chars."""
        cleaned = "".join(ch for ch in raw if ch.isprintable() and ch != "\x7f")
        return cleaned.strip()[:64]

    def _validate_targets(self) -> None:
        """Apply :meth:`_scrub_target` to every entry in-place."""
        if self.location_targets is None:
            return
        self.location_targets = [
            self._scrub_target(t)
            for t in self.location_targets
            if isinstance(t, str) and t.strip()
        ]


class FinalizeResponse(BaseModel):
    """Response for ``POST /onboarding/finalize``."""

    first_run_id: str = Field(
        description=(
            "Opaque id the frontend mounts on <ScanProgressStrip />. "
            "MT-11 owns the SSE endpoint that streams progress for it."
        ),
    )
    profile_committed_at: str = Field(
        description="ISO-8601 timestamp of the profile commit.",
    )


_REPO_ROOT_PATH: Path = Path(__file__).resolve().parents[2]

# MT-187: boot-time invariant on the legacy default path. A symlink
# attack or relative-path env override would let a user redirect the
# canonical write to any file. Loud assertion at import time means the
# deploy never starts in that state.
assert DEFAULT_PROFILE_PATH.is_absolute(), (
    f"DEFAULT_PROFILE_PATH must be absolute, got {DEFAULT_PROFILE_PATH!r}"
)
if DEFAULT_PROFILE_PATH.exists():
    assert not DEFAULT_PROFILE_PATH.is_symlink(), (
        f"DEFAULT_PROFILE_PATH must not be a symlink: {DEFAULT_PROFILE_PATH!r}"
    )


def _commit_profile_to_disk(target: Path, profile: CandidateProfile) -> int:
    """Sync helper: serialise + atomically replace the per-user TOML.

    MT-91: ``target`` is the actor's per-user path so userA's finalize
    cannot stomp userB's profile.

    MT-187: chmod 0o600 BEFORE the rename so the per-user profile is
    never world-readable on disk; refuse to follow a symlink at the
    target so a hostile filesystem layout cannot redirect the write.
    """
    if target.is_symlink():
        raise ValueError(
            f"refusing to write to symlink target: {target!r}",
        )
    toml_text = dumps(profile, "toml")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    tmp_path.write_text(toml_text, encoding="utf-8")
    try:
        tmp_path.chmod(0o600)
    except OSError:
        log.debug("chmod 0o600 on profile failed", exc_info=True)
    tmp_path.replace(target)
    return len(toml_text.encode("utf-8"))


@router.post("/onboarding/finalize", response_model=FinalizeResponse)
async def finalize(
    body: FinalizeRequest,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_db)],
    request: Request,
    accept_language: Annotated[str | None, Header(alias="accept-language")] = None,
) -> FinalizeResponse:
    """Commit the parsed profile and the two-question answers, return a run id.

    Steps:

    1. Atomically write the canonical ``candidate_profile.toml`` (the
       same path :func:`api.routes.auto_profile.commit_profile` uses).
    2. Refresh ``users.profile_embedding`` (MT-07) so the cross-user
       score-reuse path sees the freshly-onboarded profile on the next
       scoring tick. Best-effort — a fastembed / DB hiccup is swallowed
       so a transient failure cannot block onboarding completion (LLM
       scoring covers a stale embedding until the next commit).
    3. Stamp ``location_scope`` / ``location_targets`` / ``work_mode``
       onto ``user_settings.json`` so the next ingest picks them up.
       The legacy DB columns (``users.profile_committed_at`` etc.) the
       MT-06 ticket originally specified are deferred to a follow-up;
       file state is the truth in v1 and the onboarding gate already
       reads it via ``/settings/personalization``.
    4. Mint a ``first_run_id`` so the client can subscribe to MT-11's
       progress SSE bus when it lands. The actual flow enqueue is
       deferred — first runs currently kick off via the existing
       ``/procs`` controls — and the id is recorded against
       ``user_settings.json`` so a future polling endpoint can resolve
       it.

    MT-18: the visitor's locale (from the ``hireex-locale`` cookie or
    ``Accept-Language``) is persisted onto ``user_settings.json`` and
    used to resolve the welcome / shortlist-ready subject + body so a
    future Resend hook can render the localised message.
    """
    # MT-187: sanitise every target string before persistence. Pydantic
    # already bounds the list count + the per-string length; this strips
    # control bytes that would otherwise survive.
    body._validate_targets()

    locale = locale_from_request(
        accept_language,
        request.cookies.get("hireex-locale"),
    )
    welcome_subject = i18n_t(locale, "welcome_subject")
    shortlist_subject = i18n_t(locale, "shortlist_ready_subject")

    # MT-91 + MT-519: write the profile under the actor's per-user
    # slot so userA's finalize cannot overwrite userB's profile. The
    # legacy ``DEFAULT_PROFILE_PATH`` test-override branch is gone —
    # production always took the per-user path and the override never
    # surfaced cross-tenant safety. Tests that need to redirect the
    # write monkeypatch ``user_files_root`` (or the per-user resolver)
    # so a tmp_path receives the file.
    target = (
        user_files_root(_REPO_ROOT_PATH, current_user.id)
        / "config"
        / "candidate_profile.toml"
    )
    await asyncio.to_thread(_commit_profile_to_disk, target, body.profile)

    # MT-536 + MT-908: move ``recompute_user_embedding`` off the request
    # path. The fastembed cold-start was 3-8 s on a fresh container and
    # the call ran serially with ``await session.commit()`` so finalize
    # p99 hit 15-30 s — long enough that a refreshing / inattentive
    # user closed the tab before receiving ``first_run_id``. The
    # recompute is already documented as best-effort (LLM scoring
    # covers a NULL embedding until the next commit).
    #
    # MT-908 fix: pre-fix the ``asyncio.create_task(...)`` returned
    # task had no anchor; CPython 3.12 docs warn that a task created
    # without a strong reference can be GC-cancelled mid-flight, AND
    # a docker-compose redeploy mid-finalize silently dropped the
    # in-flight task because the lifespan never awaited it. Anchor
    # the task on ``request.app.state.bg_tasks`` (the lifespan-managed
    # set wired in ``api/main.py``) and tag a ``done_callback`` that
    # discards on completion. The lifespan teardown drains the set
    # with a 30 s budget on shutdown, so a graceful redeploy now
    # waits for the recompute instead of orphaning it.
    async def _bg_recompute_embedding(
        uid: UUID,
        profile: object,
    ) -> None:
        try:
            from core.db.engine import get_session

            async with get_session() as bg_session:
                await recompute_user_embedding(
                    bg_session,
                    user_id=uid,
                    profile=profile,
                )
                await bg_session.commit()
        except asyncio.CancelledError:
            # Lifespan-induced cancellation on shutdown: surface a
            # WARNING so the operator sees the abandoned recompute (a
            # fresh score tick will cover the stale embedding via the
            # LLM path until the next commit). Re-raise so the task
            # finishes its CancelledError lifecycle cleanly.
            log.warning(
                "onboarding_finalize.profile_embedding_recompute_cancelled "
                "user_id=%s",
                uid,
            )
            raise
        except Exception:
            log.exception(
                "onboarding_finalize.profile_embedding_recompute_failed user_id=%s",
                uid,
            )

    bg_task = asyncio.create_task(
        _bg_recompute_embedding(current_user.id, body.profile),
        name=f"profile-embed-{current_user.id}",
    )
    bg_tasks: set[asyncio.Task[None]] | None = getattr(
        request.app.state,
        "bg_tasks",
        None,
    )
    if bg_tasks is None:
        # Standalone test client / unit harness without the api lifespan
        # — fall back to a module-level anchor so the task isn't
        # immediately GC'd. Production always has the lifespan-owned
        # set so this branch never fires there.
        _STANDALONE_BG_TASKS.add(bg_task)
        bg_task.add_done_callback(_STANDALONE_BG_TASKS.discard)
    else:
        bg_tasks.add(bg_task)
        bg_task.add_done_callback(bg_tasks.discard)

    committed_at = datetime.now(UTC).isoformat()
    first_run_id = str(uuid4())

    # Load, stamp onboarding keys, and UPSERT — keyed on the actor's id.
    current = load_user_settings(current_user.id)
    current["onboarding_location_scope"] = body.location_scope
    current["onboarding_location_targets"] = body.location_targets or []
    current["onboarding_work_mode"] = body.work_mode
    current["onboarding_first_run_id"] = first_run_id
    current["onboarding_profile_committed_at"] = committed_at
    current["onboarding_locale"] = locale
    save_user_settings(current_user.id, current)

    # MT-530: drop the personalization cache so the OnboardingGate's
    # immediate post-finalize ``GET /settings/personalization`` reads the
    # fresh file state, not the 30 s "default" snapshot. Without this
    # the gate's ``shouldRedirect`` flips true in the navigation race
    # window and the client gets ``router.replace("/onboarding")`` mid-
    # flight, with the freshly-committed profile still on disk.
    try:
        from api.routes.settings import _PERSONALIZATION_CACHE

        _PERSONALIZATION_CACHE.delete(f"personalization:{current_user.id}")
    except Exception:
        log.exception(
            "onboarding_finalize.cache_invalidate_failed user_id=%s",
            current_user.id,
        )

    log.info(
        "onboarding_finalize first_run_id=%s scope=%s mode=%s locale=%s "
        "welcome_subject=%r shortlist_subject=%r",
        first_run_id,
        body.location_scope,
        body.work_mode,
        locale,
        welcome_subject,
        shortlist_subject,
    )
    return FinalizeResponse(
        first_run_id=first_run_id,
        profile_committed_at=committed_at,
    )
