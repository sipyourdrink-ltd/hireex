"""Onboarding draft, extraction, commit, skip, and recovery API.

Every route resolves the request identity first, so a draft is always read and
written beneath the caller's own validated UUID. Drafts live in one atomically
written ``onboarding.json`` per user with mode 0600 and expire 24 hours after the
last save; commit, reset, all-skip, and expiry remove the file.

The extraction boundary receives only concatenated extracted text plus the
selected provider/model. PDF, DOCX, and RTF uploads are parsed locally by
:mod:`domain.extract` under size and time bounds; document bytes never leave the
process, are never written to disk, and only their text reaches the model. The
model client is resolved per request from the caller's own Task 30 settings;
local providers are restricted to local single-user mode. An explicit
``app.state.onboarding_extractor`` substitutes the extractor for tests without
changing the resolved provider's consent requirement. Successful extraction
results are sanitized through the same candidate-profile model as
settings/profile persistence, so health, psychological, and personality keys are
dropped before anything is stored or returned. Recovery retains only text the
user pasted or text decoded locally; binary uploaded bytes are never persisted.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
)

from app.auth import identity
from app.demo import require_not_demo
from app.persistence import (
    UnsafeDataPath,
    atomic_write_bytes,
    remove_file,
    user_directory,
    validate_user_id,
)
from app.profile_store import (
    ProfileLimitError,
    ProfileSnapshot,
    ProfileStore,
    ProfileVersionConflict,
)
from app.routes.profile_import import require_cv_consent, selected_for_request
from app.settings_store import (
    OnboardingPatch,
    SettingsPatch,
    SettingsStore,
    UserSettings,
)
from app.tables.identity import User
from domain.extract import (
    ExtractionLimitError,
    ExtractionTextTooLarge,
    ExtractionTooLarge,
    SelectedExtractor,
    UploadedDocument,
    extract_documents,
)
from domain.onboarding import (
    DRAFT_TTL,
    MAX_DRAFT_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_NAME_LENGTH,
    MAX_TEXT_BYTES,
    MAX_TOTAL_BYTES,
    ONBOARDING_STEPS,
    SUPPORTED_MEDIA_TYPES,
    TEXT_EXTENSIONS,
    DocumentExtractor,
    ExtractionError,
    ExtractionNotConfigured,
    ExtractionRequest,
    ExtractionTimeout,
    OnboardingDraft,
    OnboardingError,
    OnboardingFileInfo,
    OnboardingProvider,
    OnboardingStep,
    RemoteCvConsent,
    ordered_steps,
    profile_is_empty,
    resolved_steps,
    sample_profile,
)
from domain.profile import CandidateProfile, sanitize_profile
from domain.sources.registry import adapter_names, list_adapters

router = APIRouter()

DRAFT_FILE_NAME = "onboarding.json"
DEFAULT_EMBEDDING_TIMEOUT_SECONDS = 5.0
DEFAULT_EXTRACTION_TIMEOUT_SECONDS = 120.0
MAX_ENCODED_FILE_BYTES = 4 * ((MAX_FILE_BYTES + 2) // 3)
_NOT_CONFIGURED_MESSAGE = (
    "No model is configured. Open Settings -> Model to add your own key or a "
    "local model, then retry, or paste the text or enter your details manually."
)


def _now() -> datetime:
    return datetime.now(UTC)


class OnboardingDraftStore:
    """Per-user, 24 hour, atomically written onboarding draft."""

    def __init__(self, data_dir: Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self._data_dir = Path(data_dir)
        if self._data_dir.is_symlink():
            raise UnsafeDataPath("data directory must not be a symlink")
        self._clock = clock or _now
        self._locks: dict[UUID, asyncio.Lock] = {}

    @contextlib.asynccontextmanager
    async def locked(self, user_id: UUID) -> AsyncIterator[None]:
        """Serialize one user's draft read-modify-write requests in this process."""

        identifier = validate_user_id(user_id)
        lock = self._locks.get(identifier)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[identifier] = lock
        async with lock:
            yield

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    def path(self, user_id: UUID) -> Path:
        return user_directory(self._data_dir, user_id) / DRAFT_FILE_NAME

    def _time(self) -> datetime:
        moment = self._clock()
        return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)

    def load(self, user_id: UUID) -> OnboardingDraft | None:
        identifier = validate_user_id(user_id)
        target = self.path(identifier)
        if target.is_symlink():
            raise UnsafeDataPath("onboarding draft must not be a symlink")
        try:
            payload = target.read_bytes()
        except FileNotFoundError:
            return None
        if len(payload) > MAX_DRAFT_BYTES:
            self.clear(identifier)
            return None
        try:
            draft = OnboardingDraft.model_validate(json.loads(payload))
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            self.clear(identifier)
            return None
        if draft.is_expired(self._time()):
            self.clear(identifier)
            return None
        return draft

    def save(self, user_id: UUID, draft: OnboardingDraft) -> OnboardingDraft:
        identifier = validate_user_id(user_id)
        moment = self._time()
        draft.updated_at = moment
        draft.expires_at = moment + DRAFT_TTL
        payload = draft.to_json()
        if len(payload) > MAX_DRAFT_BYTES:
            raise ValueError("onboarding draft is too large")
        atomic_write_bytes(self._data_dir, identifier, DRAFT_FILE_NAME, payload)
        return draft

    def clear(self, user_id: UUID) -> None:
        remove_file(self._data_dir, validate_user_id(user_id), DRAFT_FILE_NAME)


class UnavailableExtractor:
    """Fallback when this user has no usable stored model: no call, no guess."""

    async def extract(self, request: ExtractionRequest) -> dict[str, object]:
        raise ExtractionNotConfigured()


class DocumentUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    content_base64: str


class OnboardingExtractRequest(RemoteCvConsent):
    files: list[DocumentUpload] = Field(default_factory=list)
    text: str | None = None
    provider: OnboardingProvider | None = None
    model: str | None = None

    @field_validator("model")
    @classmethod
    def _model_shape(cls, value: str | None) -> str | None:
        if value is None:
            return None
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:/-")
        if not value or len(value) > 120 or value[0] in "._:/-" or set(value) - allowed:
            raise ValueError("model is malformed")
        return value


class OnboardingCommitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: dict[str, object] | None = None
    sources: dict[str, StrictBool] | None = None
    search_mode: Literal["manual", "auto", "keep"] = "keep"
    provider: OnboardingProvider | None = None
    model: str | None = None
    completed_steps: list[OnboardingStep] | None = None
    skipped_steps: list[OnboardingStep] | None = None
    expected_profile_version: StrictInt | None = Field(default=None, ge=0)
    complete: StrictBool = True

    @field_validator("model")
    @classmethod
    def _model_shape(cls, value: str | None) -> str | None:
        return OnboardingExtractRequest._model_shape(value)

    @field_validator("completed_steps", "skipped_steps")
    @classmethod
    def _unique_steps(
        cls, value: list[OnboardingStep] | None
    ) -> list[OnboardingStep] | None:
        if value is not None and len(set(value)) != len(value):
            raise ValueError("steps must be unique")
        return value


class OnboardingSkipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[OnboardingStep] = Field(default_factory=lambda: list(ONBOARDING_STEPS))

    @field_validator("steps")
    @classmethod
    def _unique_steps(cls, value: list[OnboardingStep]) -> list[OnboardingStep]:
        if len(set(value)) != len(value):
            raise ValueError("steps must be unique")
        return value


class OnboardingStatus(BaseModel):
    """Everything the onboarding UI needs to resume, review, or land."""

    model_config = ConfigDict(extra="forbid")

    initialized: bool
    ready: bool
    needs_onboarding: bool
    sample_data: bool = False
    sample_profile: CandidateProfile | None = None
    draft: OnboardingDraft | None = None
    recovery: list[str] = Field(default_factory=list)
    profile: CandidateProfile | None = None
    profile_version: int | None = None
    settings: UserSettings | None = None


def _draft_store(request: Request) -> OnboardingDraftStore:
    store: OnboardingDraftStore = request.app.state.onboarding_store
    return store


async def _locked_onboarding(
    request: Request, user: User = Depends(identity)
) -> AsyncIterator[None]:
    async with _draft_store(request).locked(user.id):
        yield


def _settings_store(request: Request) -> SettingsStore:
    store: SettingsStore = request.app.state.settings_store
    return store


def _profile_store(request: Request) -> ProfileStore:
    store: ProfileStore = request.app.state.profile_store
    return store


def _extraction_binding(
    request: Request, user_id: UUID
) -> tuple[DocumentExtractor, SelectedExtractor | None]:
    """Resolve stored settings even when a trusted test replaces the extractor."""

    selection = selected_for_request(request, user_id)
    override = getattr(request.app.state, "onboarding_extractor", None)
    if override is not None:
        return override, selection
    if selection is not None:
        return selection.extractor, selection
    return UnavailableExtractor(), None


def _extraction_timeout(request: Request) -> float:
    configured = getattr(
        request.app.state,
        "onboarding_extraction_timeout",
        DEFAULT_EXTRACTION_TIMEOUT_SECONDS,
    )
    return float(configured)


def _embedding_timeout(request: Request) -> float:
    configured = getattr(
        request.app.state,
        "onboarding_embedding_timeout",
        DEFAULT_EMBEDDING_TIMEOUT_SECONDS,
    )
    return float(configured)


def _status(
    settings: UserSettings,
    draft: OnboardingDraft | None,
    *,
    sample: bool = False,
    profile: CandidateProfile | None = None,
    profile_version: int | None = None,
) -> OnboardingStatus:
    initialized = settings.onboarding.initialized
    all_skipped = set(settings.onboarding.skipped_steps) == set(ONBOARDING_STEPS)
    completed = set(settings.onboarding.completed_steps)
    skipped = set(settings.onboarding.skipped_steps)
    if draft is not None:
        completed |= set(draft.completed_steps)
        skipped |= set(draft.skipped_steps)
    sample_data = sample or (
        initialized and all_skipped and not settings.onboarding.completed_steps
    )
    return OnboardingStatus(
        initialized=initialized,
        ready=initialized or resolved_steps(completed, skipped),
        needs_onboarding=not initialized,
        sample_data=sample_data,
        sample_profile=sample_profile() if sample_data else None,
        draft=draft,
        recovery=list(draft.recovery) if draft is not None else [],
        profile=profile,
        profile_version=profile_version,
        settings=settings,
    )


def _error(
    code: str, message: str, *, file: str | None = None
) -> OnboardingError:
    return OnboardingError(code=code, message=message, file=file)


def _limit_error(errors: list[OnboardingError]) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"error": "onboarding_limits", "errors": [e.model_dump() for e in errors]},
        headers={"Cache-Control": "no-store"},
    )


def _draft_too_large() -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={
            "error": "draft_too_large",
            "detail": (
                "The unsaved onboarding draft would be too large. The existing "
                "draft has been preserved; shorten the pasted text and retry."
            ),
        },
        headers={"Cache-Control": "no-store"},
    )


def _save_draft(
    store: OnboardingDraftStore, user_id: UUID, draft: OnboardingDraft
) -> OnboardingDraft:
    try:
        return store.save(user_id, draft)
    except ValueError as error:
        raise _draft_too_large() from error


def _validation_error(errors: list[OnboardingError]) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"error": "onboarding_invalid", "errors": [e.model_dump() for e in errors]},
        headers={"Cache-Control": "no-store"},
    )


def _profile_conflict(error: ProfileVersionConflict) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "error": "profile_version_conflict",
            "expected_version": error.expected,
            "current_version": error.current,
        },
        headers={"Cache-Control": "no-store"},
    )


def _settings_pending(profile_version: int | None) -> HTTPException:
    if profile_version is None:
        message = (
            "No profile data was written, but onboarding settings are still pending. "
            "Retry the same commit; the existing draft is preserved."
        )
    else:
        message = (
            "Profile data is saved, but onboarding settings are still pending. "
            "Retry the same commit; the existing draft is preserved."
        )
    return HTTPException(
        status_code=503,
        detail={
            "error": "onboarding_settings_pending",
            "profile_version": profile_version,
            "detail": message,
        },
        headers={"Cache-Control": "no-store"},
    )


def _schedule_pending(profile_version: int | None) -> HTTPException:
    message = (
        "Onboarding settings are saved, but the search schedule "
        "is still pending. Retry the same commit; the existing draft is preserved."
    )
    return HTTPException(
        status_code=503,
        detail={
            "error": "onboarding_schedule_pending",
            "profile_version": profile_version,
            "detail": message,
        },
        headers={"Cache-Control": "no-store"},
    )


def _plain_name(name: str) -> bool:
    return bool(
        name
        and name == name.strip()
        and name not in {".", ".."}
        and "/" not in name
        and "\\" not in name
        and "\x00" not in name
        and len(name) <= MAX_NAME_LENGTH
    )


def _extension(name: str) -> str:
    _, dot, suffix = name.rpartition(".")
    return f".{suffix.lower()}" if dot else ""


def _decoded_upper_bound(encoded: str) -> int:
    """Upper bound on decoded bytes without running the decoder."""

    if len(encoded) % 4 != 0:
        return (len(encoded) // 4 + 1) * 3
    padding = len(encoded) - len(encoded.rstrip("="))
    return (len(encoded) // 4) * 3 - padding


@dataclass
class _AcceptedFile:
    info: OnboardingFileInfo
    data: bytes
    extension: str


def _decode_uploads(
    uploads: list[DocumentUpload],
) -> tuple[list[_AcceptedFile], list[OnboardingError], list[OnboardingError]]:
    accepted: list[_AcceptedFile] = []
    errors: list[OnboardingError] = []
    limits: list[OnboardingError] = []

    # Reject structurally invalid batches before decoding any payload. The
    # encoded-length caps are upper bounds on the decoded size, so an oversized
    # base64 body never pays for a full decode.
    if len(uploads) > MAX_FILES:
        limits.append(
            _error("too_many_files", "At most six files may be uploaded at once.")
        )
    encoded_total = 0
    for upload in uploads:
        upper_bound = _decoded_upper_bound(upload.content_base64)
        encoded_total += upper_bound
        if upper_bound > MAX_FILE_BYTES:
            limits.append(
                _error(
                    "too_large",
                    "Each file must be 10 MiB or smaller.",
                    file=upload.name,
                )
            )
    if encoded_total > MAX_TOTAL_BYTES:
        limits.append(
            _error("total_too_large", "The combined upload must be 10 MiB or smaller.")
        )
    if limits:
        return [], [], limits

    for upload in uploads:
        if not _plain_name(upload.name):
            errors.append(
                _error("invalid_name", "File names must be plain names.", file=upload.name)
            )
            continue
        extension = _extension(upload.name)
        try:
            data = base64.b64decode(upload.content_base64, validate=True)
        except (binascii.Error, ValueError):
            errors.append(
                _error("unreadable", "This file could not be read.", file=upload.name)
            )
            continue

        size = len(data)
        if size > MAX_FILE_BYTES:
            limits.append(
                _error(
                    "too_large",
                    "Each file must be 10 MiB or smaller.",
                    file=upload.name,
                )
            )
            continue
        if extension not in SUPPORTED_MEDIA_TYPES:
            errors.append(
                _error(
                    "unsupported_type",
                    "Supported documents are PDF, DOCX, RTF, MD, and TXT.",
                    file=upload.name,
                )
            )
            continue
        if size == 0:
            errors.append(_error("empty", "This file is empty.", file=upload.name))
            continue
        info = OnboardingFileInfo(
            name=upload.name,
            media_type=_media_type(extension),
            size=size,
        )
        accepted.append(_AcceptedFile(info=info, data=data, extension=extension))

    return accepted, errors, limits


def _media_type(extension: str) -> str:
    return SUPPORTED_MEDIA_TYPES[extension]


def _document_texts(accepted: list[_AcceptedFile]) -> tuple[list[str], list[OnboardingError]]:
    texts: list[str] = []
    errors: list[OnboardingError] = []
    for entry in accepted:
        if entry.extension not in TEXT_EXTENSIONS:
            continue
        try:
            text = entry.data.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(
                _error(
                    "unreadable",
                    "This text file is not valid UTF-8.",
                    file=entry.info.name,
                )
            )
            continue
        if text.strip():
            texts.append(text)
    return texts, errors


def _provider_choice(
    body: OnboardingExtractRequest | OnboardingCommitRequest,
    draft: OnboardingDraft,
    settings: UserSettings,
) -> tuple[OnboardingProvider, str | None]:
    if body.provider is not None:
        provider: OnboardingProvider = body.provider
    elif draft.provider_selected and draft.llm_provider is not None:
        provider = draft.llm_provider
    elif settings.onboarding.llm_provider is not None:
        provider = settings.onboarding.llm_provider
    else:
        provider = "none"
    model = (
        body.model
        if body.model is not None
        else (draft.llm_model or settings.onboarding.llm_model)
    )
    if provider == "none":
        model = None
    return provider, model


@router.get("/api/onboarding/draft", response_model=OnboardingStatus)
async def read_onboarding_draft(
    request: Request,
    response: Response,
    user: User = Depends(identity),
    _lock: None = Depends(_locked_onboarding),
) -> OnboardingStatus:
    response.headers["Cache-Control"] = "no-store"
    settings = await _settings_store(request).get(user.id)
    draft = _draft_store(request).load(user.id)
    return _status(settings, draft)


@router.post("/api/onboarding/reset", response_model=OnboardingStatus)
async def reset_onboarding(
    request: Request,
    response: Response,
    user: User = Depends(identity),
    _lock: None = Depends(_locked_onboarding),
) -> OnboardingStatus:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    _draft_store(request).clear(user.id)
    settings = await _settings_store(request).get(user.id)
    return _status(settings, None)


@router.post("/api/onboarding/extract", response_model=OnboardingStatus)
async def extract_onboarding(
    body: OnboardingExtractRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
    _lock: None = Depends(_locked_onboarding),
) -> OnboardingStatus:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    if body.text is not None and len(body.text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise _limit_error([_error("text_too_large", "Pasted text must be 10 MiB or smaller.")])

    accepted, errors, limits = _decode_uploads(body.files)
    if limits:
        raise _limit_error(limits)

    file_texts, decode_errors = _document_texts(accepted)
    errors = errors + decode_errors
    binary_entries = [entry for entry in accepted if entry.extension not in TEXT_EXTENSIONS]
    if binary_entries:
        # Binary parsing is local and bounded; only the extracted text goes on.
        try:
            batch = await extract_documents(
                [
                    UploadedDocument(name=entry.info.name, data=entry.data)
                    for entry in binary_entries
                ]
            )
        except ExtractionTimeout:
            errors.append(
                _error(
                    "timeout",
                    "Document parsing did not finish. Paste the text or enter your "
                    "details manually.",
                )
            )
        except (ExtractionTextTooLarge, ExtractionTooLarge) as error:
            errors.append(_error(error.code, "The extracted document text is too large."))
        except ExtractionLimitError as error:
            errors.extend(error.errors)
        else:
            errors.extend(batch.errors)
            if batch.text:
                file_texts.append(batch.text)
    pasted = (body.text or "").strip()
    if body.text is not None and not pasted:
        errors.append(_error("empty", "Pasted text is empty."))
    source_text = pasted or "\n\n".join(file_texts)

    draft_store = _draft_store(request)
    settings = await _settings_store(request).get(user.id)
    draft = draft_store.load(user.id) or OnboardingDraft()
    profile_snapshot = await _profile_store(request).get(user.id)
    if draft.profile_version is None:
        draft.profile_version = profile_snapshot.version
    previous_extracted = draft.extracted
    draft.files = [entry.info for entry in accepted]
    draft.errors = errors
    draft.recovery = []
    draft.current_step = "profile"
    provider_selected = (
        body.provider is not None
        or draft.provider_selected
        or settings.onboarding.llm_provider is not None
    )
    provider, model = _provider_choice(body, draft, settings)
    draft.provider_selected = provider_selected
    draft.llm_provider = provider if provider_selected else None
    draft.llm_model = model if provider_selected else None

    if not source_text:
        if not errors:
            if accepted:
                errors.append(
                    _error("empty", "The uploaded documents produced no text.")
                )
            else:
                errors.append(
                    _error("empty_input", "Upload a document or paste your CV text.")
                )
        draft.errors = errors
        draft.extraction_status = "recovery"
        draft.recovery = ["paste", "manual"]
        draft.extracted = previous_extracted
        _save_draft(draft_store, user.id, draft)
        return _status(settings, draft)

    failure: str | None = None
    candidate: CandidateProfile | None = None
    active, selection = _extraction_binding(request, user.id)
    if selection is not None:
        call_provider: str = selection.provider
        call_model = selection.model
    else:
        call_provider, call_model = provider, model
    # Only an explicit "none" in this request is an opt-out. A "none" that was
    # merely rehydrated from the draft or the settings default never overrides
    # the model stored in the user's Settings (``selection``).
    if body.provider == "none":
        failure = "model_disabled"
    elif isinstance(active, UnavailableExtractor):
        failure = "model_not_configured"
    elif selection is None and provider == "none":
        # A server-injected test extractor still needs a selected draft model.
        # No request field can install this override or choose a real endpoint.
        failure = "model_disabled"
    if failure is not None:
        errors.append(
            _error(
                failure,
                _NOT_CONFIGURED_MESSAGE
                if failure == "model_not_configured"
                else "No model is selected. Paste the text again or enter your details manually.",
            )
        )
    else:
        require_cv_consent(body, call_provider, selection)
        try:
            async with asyncio.timeout(_extraction_timeout(request)):
                result = await active.extract(
                    ExtractionRequest(
                        text=source_text, provider=call_provider, model=call_model
                    )
                )
            candidate = sanitize_profile(result)
            if profile_is_empty(candidate):
                failure = "mismatch"
        except ExtractionTimeout:
            failure = "timeout"
        except TimeoutError:
            failure = "timeout"
        except ExtractionError as error:
            failure = error.code
        except (ValidationError, ValueError):
            failure = "mismatch"
        except Exception:
            failure = "extraction_failed"
        if failure is not None:
            errors.append(
                _error(
                    failure,
                    _NOT_CONFIGURED_MESSAGE
                    if failure == "model_not_configured"
                    else (
                        "Extraction did not finish. Paste your CV text or enter "
                        "your details manually; your draft has been kept."
                    ),
                )
            )

    if failure is not None or candidate is None:
        draft.errors = errors
        draft.extracted = previous_extracted
        draft.extraction_status = "recovery"
        draft.recovery = ["paste", "manual"]
        draft.paste_text = source_text
    else:
        draft.errors = errors
        draft.extracted = candidate
        draft.extraction_status = "ok"
        draft.recovery = []
        draft.paste_text = None
    _save_draft(draft_store, user.id, draft)
    return _status(settings, draft)


@router.post("/api/onboarding/commit", response_model=OnboardingStatus)
async def commit_onboarding(
    body: OnboardingCommitRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
    _lock: None = Depends(_locked_onboarding),
) -> OnboardingStatus:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    settings = await _settings_store(request).get(user.id)
    draft_store = _draft_store(request)
    profile_store = _profile_store(request)
    loaded = draft_store.load(user.id)
    draft = loaded or OnboardingDraft()
    current_profile = await profile_store.get(user.id)

    if loaded is None or loaded.profile_version is None:
        base_version = (
            body.expected_profile_version
            if body.expected_profile_version is not None
            else current_profile.version
        )
        rebase = False
    else:
        base_version = (
            body.expected_profile_version
            if body.expected_profile_version is not None
            else loaded.profile_version
        )
        rebase = (
            body.expected_profile_version is not None
            and body.expected_profile_version != loaded.profile_version
        )
    draft.profile_version = base_version

    candidate: CandidateProfile | None = draft.extracted
    if body.profile is not None:
        try:
            candidate = sanitize_profile(body.profile)
        except (ValidationError, ValueError) as error:
            details = [
                {
                    "loc": list(item.get("loc", ())),
                    "msg": item.get("msg", "invalid value"),
                    "type": item.get("type", "value_error"),
                }
                for item in getattr(error, "errors", lambda include_url=False: [])()
            ]
            raise HTTPException(
                status_code=422,
                detail={"error": "onboarding_invalid", "errors": details},
                headers={"Cache-Control": "no-store"},
            ) from error

    pending_matches = (
        draft.profile_pending_settings
        and draft.profile_pending_candidate is not None
        and draft.profile_pending_candidate == candidate
    )
    already_committed = (
        loaded is None
        and settings.onboarding.initialized
        and candidate is not None
        and current_profile.profile == candidate
        and (
            body.expected_profile_version is None
            or body.expected_profile_version == current_profile.version
        )
    )

    if body.sources is not None:
        unknown = set(body.sources) - set(adapter_names())
        if unknown:
            raise _validation_error(
                [_error("unknown_source", "One of the selected sources is not available.")]
            )

    provider, model = _provider_choice(body, draft, settings)
    if body.provider == "none" or provider == "none":
        provider, model = "none", None
    provider_selected = (
        body.provider is not None
        or draft.provider_selected
        or settings.onboarding.llm_provider is not None
    )

    completed = set(settings.onboarding.completed_steps) | set(draft.completed_steps)
    skipped = set(settings.onboarding.skipped_steps) | set(draft.skipped_steps)
    if (
        draft.sources
        and "sources" in draft.completed_steps
        and "sources" not in draft.skipped_steps
    ):
        skipped.discard("sources")
    completed |= set(body.completed_steps or [])
    skipped |= set(body.skipped_steps or [])
    # An explicit source selection can reopen a skipped step. A skip on this
    # request or a skipped draft must never replay an older source selection.
    if "sources" in (body.skipped_steps or []) or (body.sources is None and "sources" in skipped):
        effective_sources = None
        draft.sources = {}
    elif body.sources is not None:
        effective_sources = body.sources
        draft.sources = dict(body.sources)
    else:
        effective_sources = draft.sources or None
    if candidate is not None:
        completed.add("profile")
    if effective_sources is not None:
        completed.add("sources")
    if provider_selected:
        completed.add("ai")
    skipped -= completed

    draft.completed_steps = ordered_steps(completed)
    draft.skipped_steps = ordered_steps(skipped)
    draft.provider_selected = provider_selected
    draft.llm_provider = provider if provider_selected else None
    draft.llm_model = model if provider_selected else None

    if not body.complete:
        draft.extracted = candidate
        if candidate is not None:
            draft.recovery = []
        _save_draft(draft_store, user.id, draft)
        return _status(settings, draft, profile=candidate)

    onboarding_changes: dict[str, Any] = {
        "initialized": True,
        "completed_steps": ordered_steps(completed),
        "skipped_steps": ordered_steps(skipped),
    }
    if provider_selected:
        onboarding_changes["llm_provider"] = provider
        onboarding_changes["llm_model"] = model
    patch_kwargs: dict[str, Any] = {
        "onboarding": OnboardingPatch(**onboarding_changes),
    }
    if effective_sources is not None:
        patch_kwargs["sources"] = effective_sources
    # Legacy clients expect Auto for a usable selection, including a resumed draft.
    legacy = "search_mode" not in body.model_fields_set
    search_mode = body.search_mode
    has_source = any(
        source.available and (effective_sources or {}).get(source.name)
        for source in list_adapters()
    )
    if legacy and has_source:
        search_mode = "auto"
    if search_mode == "auto" and not has_source:
        raise _validation_error(
            [_error("auto_requires_source", "Choose an available source before enabling Auto.")]
        )
    # Turn Auto off before disabling a schedule. A new activation waits for
    # the schedule write so the worker cannot consume the previous slot.
    if search_mode == "manual":
        patch_kwargs["auto_pipeline"] = False
    try:
        settings_patch = SettingsPatch(**patch_kwargs)
    except ValidationError as error:
        raise _validation_error(
            [_error("invalid_settings", "Those onboarding choices are not valid.")]
        ) from error

    profile_snapshot: ProfileSnapshot | None = None
    if candidate is not None:
        if already_committed:
            draft.profile_version = current_profile.version
            draft.profile_pending_settings = True
            draft.profile_pending_candidate = candidate
            draft.extracted = candidate
            profile_snapshot = current_profile
        elif pending_matches and not rebase:
            if current_profile.version != base_version:
                draft.extracted = candidate
                _save_draft(draft_store, user.id, draft)
                raise _profile_conflict(
                    ProfileVersionConflict(base_version, current_profile.version)
                )
            profile_snapshot = current_profile
        else:
            try:
                profile_snapshot = await profile_store.replace(
                    user.id, candidate, expected_version=base_version
                )
            except ProfileVersionConflict as error:
                draft.extracted = candidate
                _save_draft(draft_store, user.id, draft)
                raise _profile_conflict(error) from None
            except ProfileLimitError as error:
                draft.extracted = candidate
                _save_draft(draft_store, user.id, draft)
                raise _validation_error([_error("profile_too_large", str(error))]) from error
            draft.profile_version = profile_snapshot.version
            draft.profile_pending_settings = True
            draft.profile_pending_candidate = candidate
            draft.extracted = candidate
    _save_draft(draft_store, user.id, draft)
    saved_version = profile_snapshot.version if profile_snapshot is not None else None

    try:
        updated_settings = await _settings_store(request).update(user.id, settings_patch)
    except Exception:
        # The two stores are independent: the profile write above is already
        # durable. Keep the draft as the recovery marker and report the partial
        # state instead of pretending the whole commit succeeded.
        raise _settings_pending(saved_version) from None

    if search_mode != "keep":
        from app.routes.discovery import scheduler_for
        from app.services.scheduler import SchedulePatch

        try:
            scheduler = scheduler_for(request)
            schedule = await scheduler.get(user.id)
            now = datetime.now(UTC)
            if search_mode == "manual":
                if schedule.enabled:
                    await scheduler.disable(user.id)
            elif (
                not schedule.enabled
                or schedule.next_run_at is None
                or (
                    not updated_settings.auto_pipeline
                    and (schedule.mode != "lite" or schedule.next_run_at > now)
                )
            ):
                # A due Lite slot can be the result of an uncertain write. An
                # active schedule may also have advanced since the last response.
                await scheduler.configure(
                    user.id,
                    SchedulePatch(enabled=True, mode="lite", next_run_at=now),
                    now=now,
                )
        except Exception:
            # Schedule changes are retryable: settings may already be durable,
            # but the draft must be preserved and success must not be claimed.
            # Committing again (same payload) will finish the schedule step.
            raise _schedule_pending(saved_version) from None

    if search_mode == "auto" and not updated_settings.auto_pipeline:
        try:
            updated_settings = await _settings_store(request).update(
                user.id, SettingsPatch(auto_pipeline=True)
            )
        except Exception:
            raise _settings_pending(saved_version) from None

    draft_store.clear(user.id)

    refresh = getattr(request.app.state, "onboarding_embedding_refresh", None)
    if refresh is not None and profile_snapshot is not None:
        with contextlib.suppress(Exception):
            # Best-effort and bounded: commit durability is already complete.
            async with asyncio.timeout(_embedding_timeout(request)):
                await refresh(user.id, profile_snapshot.profile)

    return _status(
        updated_settings,
        None,
        profile=profile_snapshot.profile if profile_snapshot is not None else None,
        profile_version=saved_version,
    )


@router.post("/api/onboarding/skip", response_model=OnboardingStatus)
async def skip_onboarding_step(
    body: OnboardingSkipRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
    _lock: None = Depends(_locked_onboarding),
) -> OnboardingStatus:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    settings = await _settings_store(request).get(user.id)
    draft_store = _draft_store(request)
    draft = draft_store.load(user.id) or OnboardingDraft()

    if settings.onboarding.initialized:
        return _status(settings, draft)

    completed = set(settings.onboarding.completed_steps) | set(draft.completed_steps)
    skipped = set(settings.onboarding.skipped_steps) | set(draft.skipped_steps)
    skipped |= set(body.steps)
    skipped -= completed
    resolved = resolved_steps(completed, skipped)

    updated_settings = await _settings_store(request).update(
        user.id,
        SettingsPatch(
            onboarding=OnboardingPatch(
                initialized=resolved,
                completed_steps=ordered_steps(completed),
                skipped_steps=ordered_steps(skipped),
            )
        ),
    )
    if resolved:
        draft_store.clear(user.id)
        sample = set(skipped) == set(ONBOARDING_STEPS) and not completed
        return _status(updated_settings, None, sample=sample)

    draft.completed_steps = ordered_steps(completed)
    draft.skipped_steps = ordered_steps(skipped)
    remaining = [step for step in ONBOARDING_STEPS if step not in completed | skipped]
    if remaining:
        draft.current_step = remaining[0]
    _save_draft(draft_store, user.id, draft)
    return _status(updated_settings, draft)
