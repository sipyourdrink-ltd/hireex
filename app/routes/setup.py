"""First-run setup status.

The route reports the caller's persisted settings: source choices, completed and
skipped onboarding steps, and the selected model provider. Before readiness the
database is not verified, so a fresh default snapshot is returned without
touching it; once ready, the per-user settings store is the only source. The DTO
is unchanged and every source starts disabled.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.auth import identity
from app.settings_store import SettingsStore, UserSettings
from domain.sources.registry import list_adapters

AVAILABLE_SOURCES: tuple[tuple[str, str], ...] = (
    ("greenhouse", "Greenhouse"),
    ("lever", "Lever"),
    ("ashby", "Ashby"),
    ("remoteok", "RemoteOK"),
    ("smartrecruiters", "SmartRecruiters"),
    ("workable", "Workable"),
    ("rippling", "Rippling"),
)

SETUP_STEPS: tuple[tuple[str, str], ...] = (
    ("profile", "Profile"),
    ("sources", "Job sources"),
    ("ai", "AI model"),
)

StepState = Literal["pending", "complete", "skipped"]


class SetupSource(BaseModel):
    id: str
    label: str
    available: bool
    enabled: bool


class LlmStatus(BaseModel):
    configured: bool
    provider: str | None
    model: str | None


class SetupStep(BaseModel):
    id: str
    title: str
    status: StepState
    required: bool


class SetupStatus(BaseModel):
    first_run: bool
    ready: bool
    steps: list[SetupStep]
    sources: list[SetupSource]
    llm: LlmStatus


@dataclass
class SetupState:
    """A snapshot view over persisted per-user settings."""

    enabled_sources: frozenset[str] = field(default_factory=frozenset)
    completed_steps: frozenset[str] = field(default_factory=frozenset)
    skipped_steps: frozenset[str] = field(default_factory=frozenset)
    llm_provider: str | None = None
    llm_model: str | None = None
    initialized: bool = False

    @property
    def first_run(self) -> bool:
        return (
            not self.initialized
            and not self.enabled_sources
            and not self.completed_steps
            and not self.skipped_steps
            and self.llm_provider is None
        )

    def snapshot(self, *, ready: bool) -> SetupStatus:
        steps: list[SetupStep] = []
        for step_id, title in SETUP_STEPS:
            if step_id in self.completed_steps:
                state: StepState = "complete"
            elif step_id in self.skipped_steps:
                state = "skipped"
            else:
                state = "pending"
            steps.append(SetupStep(id=step_id, title=title, status=state, required=False))

        available = {entry.name for entry in list_adapters() if entry.available}
        sources = [
            SetupSource(
                id=source_id,
                label=label,
                available=source_id in available,
                enabled=source_id in available and source_id in self.enabled_sources,
            )
            for source_id, label in AVAILABLE_SOURCES
        ]
        return SetupStatus(
            first_run=self.first_run,
            ready=ready,
            steps=steps,
            sources=sources,
            llm=LlmStatus(
                configured=self.llm_provider is not None,
                provider=self.llm_provider,
                model=self.llm_model if self.llm_provider is not None else None,
            ),
        )


def setup_status_from_settings(settings: UserSettings, *, ready: bool) -> SetupStatus:
    """Render the unchanged setup DTO from one user's persisted document."""

    flags = settings.sources.model_dump()
    state = SetupState(
        enabled_sources=frozenset(name for name, enabled in flags.items() if enabled),
        completed_steps=frozenset(settings.onboarding.completed_steps),
        skipped_steps=frozenset(settings.onboarding.skipped_steps),
        llm_provider=settings.onboarding.llm_provider,
        llm_model=settings.onboarding.llm_model,
        initialized=settings.onboarding.initialized,
    )
    return state.snapshot(ready=ready)


router = APIRouter()


@router.get("/api/setup/status", response_model=SetupStatus)
async def setup_status(request: Request) -> SetupStatus:
    readiness = getattr(request.app.state, "readiness", None)
    ready = bool(getattr(readiness, "ready", False))
    settings = request.app.state.settings
    if not ready and settings.local_single_user:
        return SetupState().snapshot(ready=False)
    user = await identity(request)
    if not ready:
        return SetupState().snapshot(ready=False)
    store: SettingsStore = request.app.state.settings_store
    return setup_status_from_settings(await store.get(user.id), ready=True)
