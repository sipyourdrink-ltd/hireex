"""Prompt routes: read and edit ``prompts/score_job.md`` and ``filter_job.md``.

Size guards (10 KB for score, 4 KB for filter) keep the prompt budget
in check: the scoring prompt should stay ≤ 6 KB and the pre-filter
≤ 2 KB. The small margin above those targets means a live edit saving
a temporarily bloated prompt does not 400, but we still refuse
obviously runaway payloads.

MT-333 / MT-335: the two POST endpoints rewrite GLOBAL repo-root files
shared by every tenant. Mounted under :func:`require_engine_room_writes`
so a Free / Plus / Pro user (or a Nerd Pack subscriber) cannot poison
scoring fleet-wide via curl.

MT-606: the GET handlers are gated identically to the POSTs because
the prompt body IS the differentiator — months of operator tuning
sit verbatim in those two files, and the legacy "reads stay open"
contract leaked the entire rubric to every free-tier sign-in.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response

from api.deps.auth import require_engine_room_writes
from api.schemas import PromptPayload

# ``api/routes/prompts.py`` → parents[2] == repo root.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCORE_PROMPT = _REPO_ROOT / "prompts" / "score_job.md"
_FILTER_PROMPT = _REPO_ROOT / "prompts" / "filter_job.md"

_SCORE_LIMIT_BYTES = 10 * 1024
_FILTER_LIMIT_BYTES = 4 * 1024

router = APIRouter(tags=["prompts"])


def _read_prompt(path: Path) -> Response:
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"prompt not found: {path.name}")
    return Response(path.read_text(encoding="utf-8"), media_type="text/plain")


@router.get(
    "/prompt/score",
    response_class=Response,
    dependencies=[Depends(require_engine_room_writes)],
    responses={404: {"description": "prompt file not found on disk"}},
)
async def read_score_prompt() -> Response:
    """Return the current score prompt as ``text/plain``.

    MT-606: gated like the POST so a free-tier ``curl /prompt/score``
    cannot exfiltrate the operator's tuned scoring rubric — the
    single asset that differentiates the Pro pricing tier.
    """
    return _read_prompt(_SCORE_PROMPT)


@router.post(
    "/prompt/score",
    dependencies=[Depends(require_engine_room_writes)],
    responses={400: {"description": "Payload exceeds 10 KB size cap"}},
)
async def write_score_prompt(payload: PromptPayload) -> dict[str, int]:
    """Overwrite ``prompts/score_job.md`` after enforcing the 10 KB guard.

    MT-333: admin-only (global file shared across every tenant).
    """
    size = len(payload.content.encode("utf-8"))
    if size > _SCORE_LIMIT_BYTES:
        raise HTTPException(status_code=400, detail="prompt too large (>10 KB)")
    _SCORE_PROMPT.write_text(payload.content, encoding="utf-8")
    return {"bytes": size}


@router.get(
    "/prompt/filter",
    response_class=Response,
    dependencies=[Depends(require_engine_room_writes)],
    responses={404: {"description": "prompt file not found on disk"}},
)
async def read_filter_prompt() -> Response:
    """Return the current filter prompt as ``text/plain``.

    MT-606: gated identically to ``/prompt/score`` — see the docstring
    on :func:`read_score_prompt`.
    """
    return _read_prompt(_FILTER_PROMPT)


@router.post(
    "/prompt/filter",
    dependencies=[Depends(require_engine_room_writes)],
    responses={400: {"description": "Payload exceeds 4 KB size cap"}},
)
async def write_filter_prompt(payload: PromptPayload) -> dict[str, int]:
    """Overwrite ``prompts/filter_job.md`` after enforcing the 4 KB guard.

    MT-333: admin-only (global file shared across every tenant).
    """
    size = len(payload.content.encode("utf-8"))
    if size > _FILTER_LIMIT_BYTES:
        raise HTTPException(status_code=400, detail="filter prompt too large (>4 KB)")
    _FILTER_PROMPT.write_text(payload.content, encoding="utf-8")
    return {"bytes": size}
