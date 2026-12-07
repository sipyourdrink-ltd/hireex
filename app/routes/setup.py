"""First-run setup status.

The route reports what the process actually knows at boot: no source has been
selected, no model provider is configured, and no onboarding step is complete.
Persistence and user-specific values arrive with the settings store; until then
this state is explicit rather than invented.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

AVAILABLE_SOURCES: tuple[tuple[str, str], ...] = (
    ("greenhouse", "Greenhouse"),
    ("lever", "Lever"),
    ("ashby", "Ashby"),
    ("remoteok", "RemoteOK"),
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
    """What the process has configured so far.

    Defaults describe a genuinely fresh installation; a later task replaces the
    in-memory fields with the persistent per-user settings store.
    """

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

        sources = [
            SetupSource(
                id=source_id,
                label=label,
                available=True,
                enabled=source_id in self.enabled_sources,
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


router = APIRouter()


@router.get("/api/setup/status", response_model=SetupStatus)
async def setup_status(request: Request) -> SetupStatus:
    state: SetupState = request.app.state.setup
    readiness = getattr(request.app.state, "readiness", None)
    ready = bool(getattr(readiness, "ready", False))
    return state.snapshot(ready=ready)
