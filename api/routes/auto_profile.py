"""Auto-profile extraction endpoints.

Two routes live here:

- ``POST /settings/auto_profile`` accepts one or more resume / notes
  files (PDF / DOCX / MD / TXT), runs text extraction via
  :mod:`core.extractors`, feeds the concatenated text into the LLM
  free-tier chain (``OpenRouterBackend.complete_text_chain``), and
  returns a *draft* ``CandidateProfile`` JSON without writing anything
  to disk.
- ``POST /settings/commit_profile`` takes a finalized profile JSON,
  backs up ``config/candidate_profile.toml`` to ``.bak.toml``, and
  writes the new TOML atomically (temp-file rename).

Nothing here is auto-invoked — the user clicks a button in
``/settings``. The feature is strictly opt-in on top of the existing
manual profile editor.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import re
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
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
from core.llm.backends.openrouter import AllTiersExhausted, OpenRouterBackend
from core.llm.free_pool.runtime import get_free_chain
from core.llm.json_salvage import salvage_json
from core.llm.safe_prompt import (
    PromptInjectionEcho,
    assert_no_instruction_echo,
    system_guard_clause,
    wrap_user_text,
)
from core.profile import (
    DEFAULT_PROFILE_PATH,
    CandidateProfile,
    dumps,
)
from core.scoring.reuse import recompute_user_embedding
from core.settings.personalization import user_files_root

log = logging.getLogger(__name__)
router = APIRouter(tags=["settings"])

# Hard guards on the multipart payload. The LLM cost is capped by the
# 60K concat limit; these guards prevent the endpoint from having to
# decode a 100 MB PDF before it can reject it.
#
# MT-06 — the drop-zone advertises "Up to 10 MB total" across multiple
# files. The per-file ceiling stays as a defense-in-depth backstop: a
# malicious caller can't bypass the total cap with one giant upload.
MAX_FILES: Final[int] = 10
MAX_BYTES_PER_FILE: Final[int] = 10 * 1024 * 1024  # 10 MiB
MAX_BYTES_TOTAL: Final[int] = 10 * 1024 * 1024  # 10 MiB across all files

# MT-189: hard wall-clock cap on each extractor call.
_EXTRACT_TIMEOUT_S: Final[float] = 15.0

_PROFILE_TAG = re.compile(
    r"<profile_json>\s*(.+?)\s*</profile_json>",
    re.DOTALL | re.IGNORECASE,
)
_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_EXTRACT_PROMPT_PATH: Final[Path] = _REPO_ROOT / "prompts" / "extract_profile.md"

# MT-939: hard caps on the OR text-chain. Each tier gets 30 s of wall-
# clock; the whole chain (5 tiers × 30 s + overhead) is wrapped at 90 s
# so the wizard's "Reading your résumé…" spinner cannot hang forever
# when every free model is slow.
_PER_TIER_TIMEOUT_S: Final[float] = 30.0
_CHAIN_TIMEOUT_S: Final[float] = 90.0
# Legacy global backup path. The per-user write path below derives a
# sibling .bak.toml under each user's slot; this constant is kept so
# tests that monkeypatch it for the legacy single-tenant flow keep
# passing during the cut-over.
_BACKUP_PATH: Final[Path] = DEFAULT_PROFILE_PATH.parent / "candidate_profile.bak.toml"


def _user_profile_path(user_id: Any) -> Path:
    """Return ``users/{user_id}/config/candidate_profile.toml`` (MT-91)."""
    return user_files_root(_REPO_ROOT, user_id) / "config" / "candidate_profile.toml"


class AutoProfileResponse(BaseModel):
    """Response body for ``POST /settings/auto_profile``."""

    draft_profile: dict[str, Any] = Field(
        ...,
        description="Parsed CandidateProfile JSON (preview only)",
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="User-safe warnings (truncation, empty files, etc.)",
    )
    token_cost: int = Field(
        default=0,
        description="Provider-reported total_tokens for the extraction call",
    )
    model_used: str = Field(
        default="",
        description="OpenRouter model id of the tier that answered",
    )


class CommitProfileRequest(BaseModel):
    """Body for ``POST /settings/commit_profile``."""

    profile: CandidateProfile


class CommitProfileResponse(BaseModel):
    """Response body for ``POST /settings/commit_profile``."""

    written_bytes: int
    backup_path: str | None = None


def _extract_profile_block(raw: str) -> dict[str, Any]:
    """Return the parsed ``<profile_json>`` body as a dict.

    Resolution order:

    1. Tag-shape match (``<profile_json>...</profile_json>``) — honours
       the prompt contract verbatim.
    2. :func:`core.llm.json_salvage.salvage_json` — handles fenced
       JSON, trailing commas, prose-around-JSON, truncated tails. Only
       a salvaged value that *looks* like a profile (top-level dict
       with at least one expected key) is accepted; anything else
       falls through to the fallback chain.

    Args:
        raw: Raw LLM response body.

    Returns:
        Parsed JSON object as a dict.

    Raises:
        ValueError: when neither the tag match nor :func:`salvage_json`
            yields a profile-shaped dict. The caller maps this to a
            ``llm_no_json`` 422 so the model fallback chain advances on
            the next user retry.
    """
    match = _PROFILE_TAG.search(raw)
    if match:
        try:
            parsed = json.loads(match.group(1).strip())
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            # Tag wrapper was honoured but body itself is malformed —
            # let salvage have a shot before giving up.
            pass

    salvaged = salvage_json(raw)
    if isinstance(salvaged, dict) and _looks_like_profile(salvaged):
        return salvaged

    raise ValueError(
        "model response did not contain a profile-shaped JSON block",
    )


def _looks_like_profile(payload: dict[str, Any]) -> bool:
    """Return True when ``payload`` carries any expected profile key.

    The wizard's ``CandidateProfile`` schema is wide; we only need a
    cheap top-level shape check to reject hallucinated dicts (e.g. an
    error envelope or a chain-of-thought block) before passing the
    body to pydantic. Any single recognised key is enough — pydantic
    runs the strict validation downstream and emits the
    ``llm_invalid_schema`` 422 if the body is wrong-shape internally.
    """
    expected = {
        "candidateProfile",
        "candidate_profile",
        "headline",
        "summary",
        "skills",
        "experience",
        "core",
        "secondary",
        "exploratory",
        "constraints",
        "target_roles",
    }
    return any(key in payload for key in expected)


@router.post("/settings/auto_profile", response_model=AutoProfileResponse)
async def auto_profile(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_db)],
    files: Annotated[
        list[UploadFile],
        File(description="1..N resume / notes files (pdf, docx, md, txt)"),
    ],
) -> AutoProfileResponse:
    """Extract a draft ``CandidateProfile`` from uploaded resume files.

    Returns a preview JSON — no files are written to disk. The caller
    commits the result via :func:`commit_profile`.

    MT-28 / MT-230 (L3): the LLM call's wallet debit lands via
    ``core.billing.wallet.consume_for_completion`` after the chain
    returns; the per-row ``model_calls`` audit row carries the actor's
    UUID + the actual ``model_used``.
    """
    # MT-531: every error path now returns ``{detail, kind}`` so the
    # client can distinguish "ask the user to paste their text"
    # (extract_empty / extract_unsupported) from "model hiccup, retry
    # the SAME bytes" (llm_no_json / llm_invalid_schema / etc.).
    # Substring-matching FastAPI's envelope from the SPA was brittle
    # and bounced LLM-side failures into the paste-text loop.
    if not files:
        raise HTTPException(
            status_code=422,
            detail={"kind": "no_files", "detail": "no files supplied"},
        )
    if len(files) > MAX_FILES:
        raise HTTPException(
            status_code=422,
            detail={
                "kind": "too_many_files",
                "detail": f"too many files: {len(files)} > {MAX_FILES}",
            },
        )

    # Phase 1: decode each upload. Reject early on oversized / malformed
    # input so we don't pay LLM cost for a failed request.
    chunks: list[tuple[str, str]] = []
    warnings: list[str] = []
    total_bytes = 0
    for index, upload in enumerate(files):
        label = f"file{index + 1}"
        raw = await upload.read()
        if len(raw) > MAX_BYTES_PER_FILE:
            raise HTTPException(
                status_code=413,
                detail={
                    "kind": "file_too_large",
                    "detail": (
                        f"{upload.filename or label}: "
                        f"{len(raw)} bytes exceeds {MAX_BYTES_PER_FILE}"
                    ),
                },
            )
        total_bytes += len(raw)
        if total_bytes > MAX_BYTES_TOTAL:
            # MT-06: enforce the drop-zone's advertised "10 MB total"
            # ceiling. The frontend pre-checks this client-side; the
            # server-side guard catches direct API callers (e.g. curl)
            # and lying browsers.
            raise HTTPException(
                status_code=413,
                detail={
                    "kind": "total_too_large",
                    "detail": (
                        f"Together that's over "
                        f"{MAX_BYTES_TOTAL // (1024 * 1024)} MB"
                        " — trim it down a bit?"
                    ),
                },
            )
        # Size + mime only — never the filename or contents.
        log.info(
            "auto_profile_upload label=%s bytes=%d mime=%s",
            label,
            len(raw),
            upload.content_type or "unknown",
        )
        try:
            # MT-189: wrap the parser in ``asyncio.wait_for`` so a
            # pypdf hot-loop CVE cannot pin a request thread for tens
            # of seconds.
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
                "extract_timeout label=%s filename=%s bytes=%d",
                label,
                upload.filename,
                len(raw),
            )
            raise HTTPException(
                status_code=422,
                detail={
                    "kind": "extract_timeout",
                    "detail": f"{upload.filename or label}: extraction_timeout",
                },
            ) from exc
        except UnsupportedFileError as exc:
            # MT-537: surface ``extension_mismatch`` as its own kind so
            # the SPA can route the security-failure case (DOCX with a
            # ``.pdf`` suffix) to the paste-text recovery, distinct
            # from the truly-unsupported suffix path.
            msg = str(exc)
            kind = (
                "extension_mismatch"
                if msg.startswith("extension_mismatch")
                else "extract_unsupported"
            )
            raise HTTPException(
                status_code=415,
                detail={"kind": kind, "detail": msg},
            ) from exc
        except ExtractionError as exc:
            # MT-189: zip-bomb / similar resource attacks are 413.
            detail = str(exc)
            status_code = 413 if "decompression_bomb_blocked" in detail else 422
            kind = (
                "extract_decompression_bomb" if status_code == 413 else "extract_failed"
            )
            raise HTTPException(
                status_code=status_code,
                detail={"kind": kind, "detail": detail},
            ) from exc
        chunks.append((label, text))

    joined, concat_warnings = concat_with_limit(chunks)
    warnings.extend(concat_warnings)
    if not joined:
        raise HTTPException(
            status_code=422,
            detail={
                "kind": "extract_empty",
                "detail": "all uploaded files were empty after text extraction",
            },
        )

    # Phase 2: run the prompt through the free-tier chain. Read the
    # template off the event-loop so a cold page cache does not block
    # other requests.
    prompt_template = await asyncio.to_thread(
        _EXTRACT_PROMPT_PATH.read_text,
        encoding="utf-8",
    )
    # MT-181: wrap the user-supplied résumé blob in a randomly-fenced
    # data block so the LLM treats every byte between the fence markers
    # as data, not instructions. The guard clause names the active
    # fence value so the model can ignore in-band role-reset attempts.
    resume_block, fence = wrap_user_text("resumes", joined)
    prompt = f"{prompt_template}\n{system_guard_clause(fence)}\n{resume_block}\n"

    # MT-90: bill the actor's wallet (was admin's). The legacy
    # ``get_settings_for_user`` is keyed on email (slug-based TOML
    # lookup); the OR backend uses the UUID for the user_settings row
    # + dashboard attribution.
    settings = get_settings_for_user(current_user.email)
    backend = OpenRouterBackend(settings, user_id=current_user.id)
    # MT-941/2: read the worker-maintained dynamic free pool. Falls
    # through to the MT-939 hardcoded chain on every Redis miss/error,
    # so behaviour pre-Phase-3-deploy is identical to the static chain.
    free_chain = await get_free_chain()
    # MT-939: a content-validator is threaded into the text-chain so a
    # tier that returns prose-only HTTP-200 (no ``<profile_json>``
    # block) is treated as a tier-fall-through condition rather than
    # the chain's terminal output. Pre-MT-939 the broken
    # ``nvidia/nemotron-3-super-120b-a12b:free`` model sat at tier 0 of
    # the configured chain and routinely returned text without the
    # wrapper — every fresh user got "Try again". With the validator,
    # ``complete_text_chain`` walks past nemotron to the next tier on
    # any 200-with-no-block response. The outer ``asyncio.wait_for``
    # caps the whole chain at 90 s so the spinner can't hang on a slow
    # free pool.
    try:
        try:
            raw_text, model_used, tokens = await asyncio.wait_for(
                backend.complete_text_chain(
                    prompt=prompt,
                    max_tokens=4000,
                    temperature=0.2,
                    chain=free_chain,
                    validate=_extract_profile_block,
                    per_tier_timeout_s=_PER_TIER_TIMEOUT_S,
                ),
                timeout=_CHAIN_TIMEOUT_S,
            )
        except AllTiersExhausted as exc:
            log.warning("auto_profile_tiers_exhausted attempts=%d", len(exc.attempts))
            raise HTTPException(
                status_code=502,
                detail={
                    "kind": "llm_tiers_exhausted",
                    "detail": (
                        "All LLM tiers failed while drafting the profile. "
                        "Try again in a minute — free OpenRouter models "
                        "are rate-limited."
                    ),
                },
            ) from exc
        except TimeoutError as exc:
            log.warning("auto_profile_chain_timeout cap_s=%s", _CHAIN_TIMEOUT_S)
            raise HTTPException(
                status_code=504,
                detail={
                    "kind": "llm_chain_timeout",
                    "detail": (
                        "Drafting the profile took too long. Try again — "
                        "free OpenRouter models are slow during peak load."
                    ),
                },
            ) from exc
    finally:
        await backend.aclose()

    # MT-28 / MT-230 (L3): debit the actor's wallet for the LLM call
    # we just landed. ``consume_for_completion`` writes a
    # ``model_calls`` audit row in every case (free models = 0¢ floor;
    # paid = catalog floor or actual) and decrements the wallet on
    # paid models. Plan-gated escapes log CRITICAL but never error the
    # response — the user already got a result and the parse must
    # proceed so the wizard can finish.
    from core.billing.wallet import consume_for_completion

    await consume_for_completion(
        session,
        user_id=current_user.id,
        kind="auto_profile",
        model_used=model_used,
        completion_tokens=int(tokens or 0),
    )
    await session.commit()

    # MT-181: panic on injection-shaped echoes BEFORE the JSON parser
    # runs. A reply that smuggles ``BEGIN system`` / ``ignore prior
    # instructions`` is treated as a bad parse and the user sees a
    # generic 422; downstream pipelines never see the forged JSON.
    try:
        assert_no_instruction_echo(raw_text)
    except PromptInjectionEcho as exc:
        log.warning(
            "prompt_injection_suspected route=auto_profile fence=%s reason=%s",
            fence,
            str(exc)[:120],
        )
        raise HTTPException(
            status_code=422,
            detail={
                "kind": "llm_safety_reject",
                "detail": (
                    "extractor reply was rejected by the safety guard. "
                    "Re-run the extraction or paste the resume text "
                    "directly."
                ),
            },
        ) from exc

    # Phase 3: pull the JSON block and validate against CandidateProfile.
    # Privacy: the LLM block can echo PII parsed from the resume (name,
    # email, phone). Never embed ``exc`` (or ``raw_text``) in the 4xx
    # detail — pydantic ValidationError stringifies the offending input.
    # Log the class name server-side; surface a generic hint to the UI.
    try:
        block = _extract_profile_block(raw_text)
    except ValueError as exc:
        log.warning(
            "auto_profile_no_json_block model=%s err=%s",
            model_used,
            exc.__class__.__name__,
        )
        raise HTTPException(
            status_code=422,
            detail={
                "kind": "llm_no_json",
                "detail": (
                    f"extractor response did not contain a profile JSON "
                    f"block (model={model_used}). Try again — free-tier "
                    "models occasionally drop the wrapper tags."
                ),
            },
        ) from exc

    try:
        # MT-940: ``block`` is now the already-parsed dict (tag match or
        # ``salvage_json`` salvage) so we go through ``model_validate``
        # rather than ``model_validate_json`` — the latter would re-stringify
        # via ``json.dumps`` and re-parse for no benefit.
        profile = CandidateProfile.model_validate(block)
    except Exception as exc:  # pydantic.ValidationError + json decode errors
        log.warning(
            "auto_profile_parse_failed model=%s err=%s",
            model_used,
            exc.__class__.__name__,
        )
        raise HTTPException(
            status_code=422,
            detail={
                "kind": "llm_invalid_schema",
                "detail": (
                    f"LLM emitted JSON that did not validate against "
                    f"CandidateProfile (model={model_used}). Re-run the "
                    "extraction or paste the resume text directly."
                ),
            },
        ) from exc

    return AutoProfileResponse(
        draft_profile=profile.model_dump(mode="json"),
        warnings=warnings,
        token_cost=tokens,
        model_used=model_used,
    )


@router.post(
    "/settings/commit_profile",
    response_model=CommitProfileResponse,
)
async def commit_profile(
    body: CommitProfileRequest,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> CommitProfileResponse:
    """Serialise the finalized profile to ``candidate_profile.toml``.

    MT-91: writes go under ``users/{user_id}/config/`` so userA's
    commit cannot stomp userB's file. Tests that monkeypatch
    ``DEFAULT_PROFILE_PATH`` to a scratch path keep that override —
    the fixture's redirected target stays the canonical write target
    until the tests are updated.

    The old file (if present) is first copied to
    ``candidate_profile.bak.toml`` so the user can recover from a bad
    auto-extraction with a single ``cp`` without git history diving.
    The new file is then written atomically via tmp+rename.

    MT-07: after the disk write succeeds, refresh the user's
    ``profile_embedding`` so the cross-user score-reuse path sees the
    new profile on the next scoring tick. The recompute is best-effort:
    a fastembed / DB hiccup logs and is swallowed so a transient
    failure cannot block onboarding completion.
    """
    # MT-519: writes always go to the per-user path. Pre-MT-519 the
    # route honoured a test-override on ``DEFAULT_PROFILE_PATH`` to
    # redirect the write to a single-tenant scratch file, but in
    # production that override is never set and the branch was a
    # legacy pivot kept for old fixtures. The cross-tenant fallback
    # in ``_resolve_profile_path`` (now deleted) was the read-side
    # mirror; closing both surfaces removes the global default
    # entirely. Tests that need to redirect the write should patch
    # ``_user_profile_path`` instead — that is the single resolver
    # used by every read and write site.
    target = _user_profile_path(current_user.id)
    toml_text = dumps(body.profile, "toml")
    written, backup_path_str = await asyncio.to_thread(
        _write_profile_atomic,
        target,
        toml_text,
    )

    try:
        await recompute_user_embedding(
            session,
            user_id=current_user.id,
            profile=body.profile,
        )
        await session.commit()
    except Exception:
        # Best-effort: any failure here must NOT block the commit. The
        # LLM scoring path covers a stale or NULL embedding until the
        # next commit succeeds.
        log.exception(
            "profile_embedding_recompute_failed user_id=%s",
            current_user.id,
        )
        await session.rollback()

    # MT-530: drop the personalization cache so the OnboardingGate's
    # immediate post-commit ``GET /settings/personalization`` reads the
    # fresh file state rather than the 30 s "default" snapshot. Without
    # this the gate's ``shouldRedirect`` flips true mid-flight and the
    # client gets ``router.replace("/onboarding")`` despite a
    # successfully-committed profile. Same omission as the
    # ``/onboarding/finalize`` route fixed in tandem.
    try:
        from api.routes.settings import _PERSONALIZATION_CACHE

        _PERSONALIZATION_CACHE.delete(f"personalization:{current_user.id}")
    except Exception:
        log.exception(
            "commit_profile.cache_invalidate_failed user_id=%s",
            current_user.id,
        )

    return CommitProfileResponse(
        written_bytes=written,
        backup_path=backup_path_str,
    )


def _write_profile_atomic(target: Path, toml_text: str) -> tuple[int, str | None]:
    """Sync body of the commit flow: backup + atomic tmp+rename.

    Pulled out of :func:`commit_profile` so the disk operations can be
    scheduled off the event loop via :func:`asyncio.to_thread`.

    MT-91: backup lands as a sibling of ``target`` so per-user writes
    keep their own ``.bak.toml`` instead of stomping a shared backup.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    backup_path_str: str | None = None
    legacy_default = _REPO_ROOT / "config" / "candidate_profile.toml"
    # Tests that monkeypatch ``_BACKUP_PATH`` to a scratch tmp_path
    # rely on that exact path for the .bak.toml side-effect; honour
    # the override when the live target is also the legacy default
    # (single-tenant test path).
    if target.exists():
        if target == legacy_default or target.parent == _BACKUP_PATH.parent:
            backup = _BACKUP_PATH
        else:
            backup = target.with_name("candidate_profile.bak.toml")
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_bytes(target.read_bytes())
        backup_path_str = str(backup)
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    tmp_path.write_text(toml_text, encoding="utf-8")
    tmp_path.replace(target)
    return len(toml_text.encode("utf-8")), backup_path_str
