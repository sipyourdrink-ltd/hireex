"""Per-job local evidence links under the drawer's existing visibility and identity rules."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.auth import identity
from app.demo import require_not_demo
from app.requirement_evidence import (
    EvidenceConflict,
    EvidenceContext,
    EvidenceLink,
    EvidencePage,
    EvidenceStore,
    LinkDraft,
    LinkUpdate,
    UnknownLink,
)
from app.routes.jobs import visible_job_detail
from app.tables.identity import User
from domain.job_query import JobDetail

router = APIRouter()


async def _job_evidence(
    job_id: UUID,
    request: Request,
    response: Response,
    detail: JobDetail = Depends(visible_job_detail),
    user: User = Depends(identity),
) -> tuple[EvidenceStore, EvidenceContext]:
    """Use the same posting visibility and authenticated identity as the job drawer."""
    response.headers["Cache-Control"] = "no-store"
    profiles = request.app.state.profile_store
    snapshot = await profiles.get(user.id)
    return (
        EvidenceStore(profiles.data_dir, user.id, job_id),
        EvidenceContext.from_detail(detail, snapshot.profile, snapshot.version),
    )


@router.get("/api/jobs/{job_id}/evidence", response_model=EvidencePage)
def job_evidence(
    evidence: tuple[EvidenceStore, EvidenceContext] = Depends(_job_evidence),
) -> EvidencePage:
    store, context = evidence
    return context.page(store.read())


def _save_evidence(
    evidence: tuple[EvidenceStore, EvidenceContext],
    draft: LinkDraft | LinkUpdate,
    link_id: UUID | None = None,
) -> EvidenceLink:
    store, context = evidence
    try:
        return store.save(context, draft, link_id)
    except EvidenceConflict as error:
        raise HTTPException(409, detail=str(error), headers={"Cache-Control": "no-store"}) from None
    except UnknownLink:
        raise HTTPException(
            404, detail="link_not_found", headers={"Cache-Control": "no-store"}
        ) from None


@router.post(
    "/api/jobs/{job_id}/evidence",
    response_model=EvidenceLink,
    status_code=201,
    dependencies=[Depends(require_not_demo)],
)
def create_job_evidence(
    draft: LinkDraft,
    evidence: tuple[EvidenceStore, EvidenceContext] = Depends(_job_evidence),
) -> EvidenceLink:
    return _save_evidence(evidence, draft)


@router.put(
    "/api/jobs/{job_id}/evidence/{link_id}",
    response_model=EvidenceLink,
    dependencies=[Depends(require_not_demo)],
)
def edit_job_evidence(
    link_id: UUID,
    draft: LinkUpdate,
    evidence: tuple[EvidenceStore, EvidenceContext] = Depends(_job_evidence),
) -> EvidenceLink:
    return _save_evidence(evidence, draft, link_id)


@router.delete(
    "/api/jobs/{job_id}/evidence/{link_id}",
    status_code=204,
    dependencies=[Depends(require_not_demo)],
)
def delete_job_evidence(
    link_id: UUID,
    evidence: tuple[EvidenceStore, EvidenceContext] = Depends(_job_evidence),
) -> Response:
    try:
        evidence[0].delete(link_id)
    except UnknownLink:
        raise HTTPException(
            404, detail="link_not_found", headers={"Cache-Control": "no-store"}
        ) from None
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
