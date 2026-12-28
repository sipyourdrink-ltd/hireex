"""Onboarding draft state, limits, and extraction boundary.

Onboarding is a three-step, resumable flow (profile/CV, sources, AI). This module
owns the data the flow may keep: uploaded-file metadata, an optional sanitized
extraction result, the user's unresolved text, step progress, and the selected
model. It never stores uploaded bytes and it never defines a second profile
shape: extraction results pass through :func:`sanitize_profile`, so health,
psychological, and personality material cannot enter a draft.

The only retained document text is what the user pasted, or text decoded from a
TXT/MD upload, and only while extraction is unresolved. Binary uploads (PDF,
DOCX, RTF) are never written to disk; Task 31 owns parsing them.

The extraction boundary is intentionally narrow. A :class:`DocumentExtractor`
receives only the text to interpret plus the selected provider and model; it does
not receive a user id, file name, or stored profile. The production default is the
model stored in the user's Settings; when none is usable the extractor raises
:class:`ExtractionNotConfigured`, so the API can point to Settings and offer
paste/manual recovery instead of fabricating an extraction.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from domain.llm import REMOTE_PROVIDER_NAMES, RemoteCvConsentTarget
from domain.profile import CandidateProfile

OnboardingStep = Literal["profile", "sources", "ai"]
ONBOARDING_STEPS: tuple[OnboardingStep, ...] = ("profile", "sources", "ai")
OnboardingProvider = Literal["none", "ollama", "openai", "anthropic", "google"]
ExtractionStatus = Literal["none", "ok", "recovery"]

# Stored Task 30 provider names (``domain.llm.ProviderName``) whose CV
# extraction sends the document text to a remote endpoint. ``local`` and
# ``apple_local`` stay on the device and never need remote consent.
REMOTE_CV_PROVIDERS: frozenset[str] = REMOTE_PROVIDER_NAMES
LOCAL_CV_PROVIDERS: frozenset[str] = frozenset({"local", "apple_local"})
REMOTE_CV_CONSENT_ERROR = "remote_cv_consent_required"
REMOTE_CV_CONSENT_CHANGED = "remote_cv_destination_changed"
RecoveryOption = Literal["paste", "manual"]

MAX_FILES = 6
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 10 * 1024 * 1024
MAX_TEXT_BYTES = 10 * 1024 * 1024
MAX_NAME_LENGTH = 255
DRAFT_TTL = timedelta(hours=24)
MAX_DRAFT_BYTES = 2 * MAX_TEXT_BYTES + 64 * 1024

SUPPORTED_MEDIA_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".rtf": "application/rtf",
    ".md": "text/markdown",
    ".txt": "text/plain",
}
TEXT_EXTENSIONS: frozenset[str] = frozenset({".md", ".txt"})


class OnboardingError(BaseModel):
    """One honest, content-free explanation of a file or extraction problem."""

    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    file: str | None = None


class OnboardingFileInfo(BaseModel):
    """Metadata for one accepted upload; document bytes are never retained."""

    model_config = ConfigDict(extra="forbid")

    name: str
    media_type: str
    size: int = Field(ge=0)

    @field_validator("name")
    @classmethod
    def _plain_name(cls, value: str) -> str:
        if (
            not value
            or value in {".", ".."}
            or "/" in value
            or "\\" in value
            or "\x00" in value
            or len(value) > MAX_NAME_LENGTH
        ):
            raise ValueError("name must be a plain file name")
        return value


class OnboardingDraft(BaseModel):
    """Resumable per-user onboarding work, persisted as JSON with mode 0600.

    ``paste_text`` is retained only while extraction is unresolved so a timeout
    or parser failure cannot erase what the user typed. The retained value is
    text the user pasted or text decoded from a TXT/MD upload; binary uploads are
    never written to disk. It is cleared the moment extraction succeeds, and the
    whole draft is removed by commit, reset, all-skip, or the 24 hour expiry.

    ``profile_version`` is the optimistic base version the visible review edits
    were built on. ``profile_pending_settings`` records that a profile write
    already succeeded but the settings write did not; ``profile_pending_candidate``
    is the exact candidate that was written, so a retry can finish the same commit
    without creating a duplicate profile version while a changed candidate still
    writes deliberately.
    """

    model_config = ConfigDict(extra="forbid")

    current_step: OnboardingStep = "profile"
    files: list[OnboardingFileInfo] = Field(default_factory=list)
    extracted: CandidateProfile | None = None
    profile_version: int | None = Field(default=None, ge=0)
    profile_pending_settings: bool = False
    profile_pending_candidate: CandidateProfile | None = None
    paste_text: str | None = Field(default=None, repr=False)
    completed_steps: list[OnboardingStep] = Field(default_factory=list)
    skipped_steps: list[OnboardingStep] = Field(default_factory=list)
    llm_provider: OnboardingProvider | None = None
    llm_model: str | None = None
    provider_selected: bool = False
    sources: dict[str, bool] = Field(default_factory=dict)
    extraction_status: ExtractionStatus = "none"
    errors: list[OnboardingError] = Field(default_factory=list)
    recovery: list[RecoveryOption] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime = Field(default_factory=lambda: datetime.now(UTC) + DRAFT_TTL)

    @field_validator("completed_steps", "skipped_steps")
    @classmethod
    def _unique_steps(cls, value: list[OnboardingStep]) -> list[OnboardingStep]:
        if len(set(value)) != len(value):
            raise ValueError("steps must be unique")
        return value

    def is_expired(self, now: datetime) -> bool:
        moment = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
        expires = self.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return expires <= moment

    def to_json(self) -> bytes:
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False).encode(
            "utf-8"
        )


@dataclass(frozen=True)
class ExtractionRequest:
    """Exactly the payload a model boundary may receive: text and model choice."""

    text: str
    provider: str
    model: str | None


class DocumentExtractor(Protocol):
    """Narrow extension point; Task 31 wires the real parser/model chain."""

    async def extract(self, request: ExtractionRequest) -> dict[str, object]: ...


class ExtractionError(RuntimeError):
    """A recoverable extraction failure with a stable, content-free code."""

    code = "extraction_failed"

    def __init__(self, message: str = "extraction failed") -> None:
        super().__init__(message)


class ExtractionTimeout(ExtractionError):
    code = "timeout"


class ExtractionMismatch(ExtractionError):
    code = "mismatch"


class ExtractionUnavailable(ExtractionError):
    code = "extraction_unavailable"


class ExtractionNotConfigured(ExtractionError):
    """No usable model is stored for this user; the fix lives in Settings."""

    code = "model_not_configured"


class ExtractionEmpty(ExtractionError):
    code = "empty"


class RemoteCvConsent(BaseModel):
    """One extraction only. The caller echoes the destination they were shown."""

    model_config = ConfigDict(extra="forbid")

    confirm_remote_cv: StrictBool = False
    remote_cv_consent_for: RemoteCvConsentTarget | None = None

    def consent_error(self, provider: str, target: RemoteCvConsentTarget | None) -> str | None:
        if provider in REMOTE_CV_PROVIDERS and (
            not self.confirm_remote_cv or self.remote_cv_consent_for is None
        ):
            return REMOTE_CV_CONSENT_ERROR
        if self.remote_cv_consent_for is not None and self.remote_cv_consent_for != target:
            return REMOTE_CV_CONSENT_CHANGED
        return None


def ordered_steps(steps: set[OnboardingStep]) -> list[OnboardingStep]:
    return [step for step in ONBOARDING_STEPS if step in steps]


def resolved_steps(completed: set[OnboardingStep], skipped: set[OnboardingStep]) -> bool:
    return completed | skipped == set(ONBOARDING_STEPS)


def profile_is_empty(profile: CandidateProfile) -> bool:
    """Whether an extraction returned no usable profile content at all."""

    document = profile.model_dump(mode="json")
    return all(value is None or value == [] for value in document.values())


def sample_profile() -> CandidateProfile:
    """Clearly labelled sample data for an all-skip completion."""

    return CandidateProfile(
        full_name="Sample Candidate",
        headline="Sample data — replace with your own details",
        role_titles=["Sample Role"],
        locations=["Sample City"],
        work_modes=["remote"],
        skills=["Sample Skill"],
        summary=(
            "This is clearly marked sample data. It shows the workspace before you "
            "add your own profile."
        ),
    )
