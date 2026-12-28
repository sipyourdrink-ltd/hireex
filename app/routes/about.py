"""Public facts about this installation (LICENSE sections 4, 9.8 and 12).

Every route answers signed out. The payload holds only the operator's own
public settings and facts about the software: no user data, no secrets, no
internal addresses.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from app.config import Settings
from app.demo import is_demo
from app.routes.llm import PROVIDER_LABELS
from app.routes.setup import AVAILABLE_SOURCES
from domain.sources.registry import list_adapters

UPSTREAM_SOURCE_URL = "https://github.com/sipyourdrink-ltd/hireex"
LICENSE_NAME = "Hireex Job Seeker License 1.0"
LICENSE_ID = "LicenseRef-Hireex-JSL-1.0"

_APP = Path(__file__).resolve().parents[1]
# A wheel carries the texts in app/legal; the source tree and image keep them
# one level above the package.
_TEXT_ROOTS = (_APP / "legal", _APP.parent)


class Operator(BaseModel):
    name: str | None
    contact: str | None


class Named(BaseModel):
    id: str
    label: str


class About(BaseModel):
    version: str
    sha: str
    multi_user: bool
    demo: bool
    operator: Operator | None
    operator_missing: bool
    source_url: str
    source_url_configured: bool
    privacy_url: str | None
    license_name: str
    license_id: str
    required_notices: list[str]
    sources: list[Named]
    providers: list[Named]
    mail_enabled: bool


def _text(filename: str) -> str:
    for root in _TEXT_ROOTS:
        path = root / filename
        if path.is_file():
            return path.read_text(encoding="utf-8")
    raise HTTPException(status_code=404, detail=f"{filename} is missing from this installation")


router = APIRouter()


@router.get("/api/about", response_model=About)
async def about(request: Request) -> About:
    from app.main import build_metadata

    settings: Settings = request.app.state.settings
    build = build_metadata()
    demo = is_demo(settings)
    labels = dict(AVAILABLE_SOURCES)
    default_source = UPSTREAM_SOURCE_URL
    if build["sha"] != "dev":
        default_source = f"{UPSTREAM_SOURCE_URL}/tree/{build['sha']}"
    operator = None
    if settings.operator_name or settings.operator_contact:
        operator = Operator(name=settings.operator_name, contact=settings.operator_contact)
    return About(
        version=build["version"],
        sha=build["sha"],
        multi_user=not settings.local_single_user,
        demo=demo,
        operator=operator,
        operator_missing=settings.operator_missing,
        source_url=settings.source_url or default_source,
        source_url_configured=settings.source_url is not None,
        privacy_url=settings.privacy_url,
        license_name=LICENSE_NAME,
        license_id=LICENSE_ID,
        required_notices=[
            line for line in _text("NOTICE").splitlines() if line.startswith("Required Notice:")
        ],
        # The demo collects nothing and calls no model.
        sources=[]
        if demo
        else [
            Named(id=entry.name, label=labels.get(entry.name, entry.name))
            for entry in list_adapters()
        ],
        providers=[]
        if demo
        else [
            Named(id=name, label=label) for name, label in PROVIDER_LABELS.items() if name != "none"
        ],
        # A mail service receives recipient addresses; its host is not published.
        mail_enabled=settings.smtp_enabled and not demo,
    )


@router.get("/api/about/license", response_class=PlainTextResponse)
async def license_text() -> str:
    return _text("LICENSE")


@router.get("/api/about/notices", response_class=PlainTextResponse)
async def third_party_notices() -> str:
    return _text("THIRD_PARTY_NOTICES.md")
