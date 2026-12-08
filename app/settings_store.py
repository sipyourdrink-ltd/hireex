"""Per-user settings: allowlisted validation, database truth, and JSON mirror.

The database row is the source of truth. Every read starts from it, so there is
no process-global cache that could serve one user's settings to another or keep
stale values after an update in a second worker. Updates are applied as a full
document: the patch is merged into the current document, the result is validated
again, written to PostgreSQL inside a row-level-security-stamped transaction, and
mirrored atomically to a per-user JSON file before that transaction commits.

A failed mirror write rolls the transaction back. After any failed update, a
fresh transaction takes the same per-user advisory lock, reads the currently
committed row, and rewrites the mirror from it (or removes the mirror when no row
exists) while still holding that lock, so the file never claims a value older
than the latest commit. Mirror paths are derived only from a validated UUID
beneath the explicit data directory; symlinked components and non-UUID
identifiers are refused. No secret, connection string, API key, or CV text lives
in this model.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db import session_scope
from app.tables.settings import UserSettingsRow

SourceName = Literal["greenhouse", "lever", "ashby", "remoteok"]
StepId = Literal["profile", "sources", "ai"]
LlmProvider = Literal["none", "ollama", "openai", "anthropic", "google"]

SOURCE_NAMES: tuple[str, ...] = ("greenhouse", "lever", "ashby", "remoteok")
STEP_NAMES: tuple[str, ...] = ("profile", "sources", "ai")
LLM_PROVIDERS: tuple[str, ...] = ("none", "ollama", "openai", "anthropic", "google")
DEFAULT_DEDUP_THRESHOLD = 0.97
MIN_DEDUP_THRESHOLD = 0.97
MAX_NAME_LENGTH = 200
MAX_NAMES = 200
MAX_FOLLOWED_COMPANIES = 3
MAX_FOLLOWED_KEYWORDS = 5
MIRROR_FILE_NAME = "settings.json"

_WHITESPACE = re.compile(r"\s+")

logger = logging.getLogger("hireex.settings")

Threshold = Annotated[
    float,
    Field(ge=MIN_DEDUP_THRESHOLD, le=1.0, allow_inf_nan=False),
]


class UnsafeSettingsPath(RuntimeError):
    """The mirror path would leave the data directory or cross a symlink."""


def _validate_threshold(value: object) -> object:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"dedup_threshold must be a number between {MIN_DEDUP_THRESHOLD} and 1.0")
    return value


def _validate_names(value: Sequence[object]) -> list[str]:
    names: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            raise ValueError("entry must be a string")
        if entry != entry.strip() or not entry:
            raise ValueError("entry must be non-empty without surrounding whitespace")
        if len(entry) > MAX_NAME_LENGTH:
            raise ValueError(f"entry must be at most {MAX_NAME_LENGTH} characters")
        if any(ord(character) < 32 or ord(character) == 127 for character in entry):
            raise ValueError("entry must not contain control characters")
        if entry in names:
            raise ValueError("duplicate entry")
        names.append(entry)
    if len(names) > MAX_NAMES:
        raise ValueError(f"at most {MAX_NAMES} entries are allowed")
    return names


class SourceFlags(BaseModel):
    """The four public source adapters; every one starts disabled."""

    model_config = ConfigDict(extra="forbid")

    greenhouse: StrictBool = False
    lever: StrictBool = False
    ashby: StrictBool = False
    remoteok: StrictBool = False


class OnboardingState(BaseModel):
    """First-run progress owned by the user, not by a process-local object."""

    model_config = ConfigDict(extra="forbid")

    initialized: StrictBool = False
    completed_steps: list[StepId] = Field(default_factory=list)
    skipped_steps: list[StepId] = Field(default_factory=list)
    llm_provider: LlmProvider | None = None
    llm_model: str | None = None

    @field_validator("completed_steps", "skipped_steps")
    @classmethod
    def _unique_steps(cls, value: list[StepId]) -> list[StepId]:
        if len(set(value)) != len(value):
            raise ValueError("steps must be unique")
        return value

    @field_validator("llm_model")
    @classmethod
    def _validate_model(cls, value: str | None) -> str | None:
        if value is None:
            return None
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:/-")
        if not value or len(value) > 120 or value[0] in "._:/-" or set(value) - allowed:
            raise ValueError("llm_model is malformed")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> OnboardingState:
        if set(self.completed_steps) & set(self.skipped_steps):
            raise ValueError("a step cannot be both completed and skipped")
        if self.llm_model is not None and self.llm_provider in (None, "none"):
            raise ValueError("llm_model requires a configured llm_provider")
        return self


class UserSettings(BaseModel):
    """The complete validated document returned to the owner of the row."""

    model_config = ConfigDict(extra="forbid")

    sources: SourceFlags = Field(default_factory=SourceFlags)
    dedup_threshold: Threshold = DEFAULT_DEDUP_THRESHOLD
    followed_companies: list[str] = Field(default_factory=list)
    followed_keywords: list[str] = Field(default_factory=list)
    blocked_companies: list[str] = Field(default_factory=list)
    auto_pipeline: StrictBool = False
    onboarding: OnboardingState = Field(default_factory=OnboardingState)

    @field_validator("dedup_threshold", mode="before")
    @classmethod
    def _threshold_is_a_number(cls, value: object) -> object:
        return _validate_threshold(value)

    @field_validator("followed_companies", "followed_keywords", "blocked_companies")
    @classmethod
    def _valid_names(cls, value: Sequence[object]) -> list[str]:
        return _validate_names(value)

    @field_validator("followed_companies")
    @classmethod
    def _limit_companies(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_FOLLOWED_COMPANIES:
            raise ValueError(f"at most {MAX_FOLLOWED_COMPANIES} followed companies are allowed")
        return value

    @field_validator("followed_keywords")
    @classmethod
    def _limit_keywords(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_FOLLOWED_KEYWORDS:
            raise ValueError(f"at most {MAX_FOLLOWED_KEYWORDS} followed keywords are allowed")
        return value


def _company_key(value: str) -> str:
    text = unicodedata.normalize("NFKC", value)
    return _WHITESPACE.sub(" ", text).casefold().strip()


class QueryPreferences(BaseModel):
    """Bounded company/keyword terms used only to build a source query."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    companies: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()


class WorkspacePreferences(BaseModel):
    """Per-user preferences; following is a query preference, not a promise.

    A followed company or keyword narrows what a future source query asks for.
    It does not create a feed, a subscription, a filter or a notification, and
    blocking a company removes it from this user's view without touching the
    shared posting corpus or another user's visibility.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    followed_companies: list[str] = Field(default_factory=list)
    followed_keywords: list[str] = Field(default_factory=list)
    blocked_companies: list[str] = Field(default_factory=list)
    dedup_threshold: Threshold = DEFAULT_DEDUP_THRESHOLD

    @field_validator("dedup_threshold", mode="before")
    @classmethod
    def _threshold_is_a_number(cls, value: object) -> object:
        return _validate_threshold(value)

    @field_validator("followed_companies", "followed_keywords", "blocked_companies")
    @classmethod
    def _valid_names(cls, value: Sequence[object]) -> list[str]:
        return _validate_names(value)

    @field_validator("followed_companies")
    @classmethod
    def _limit_companies(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_FOLLOWED_COMPANIES:
            raise ValueError(f"at most {MAX_FOLLOWED_COMPANIES} followed companies are allowed")
        return value

    @field_validator("followed_keywords")
    @classmethod
    def _limit_keywords(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_FOLLOWED_KEYWORDS:
            raise ValueError(f"at most {MAX_FOLLOWED_KEYWORDS} followed keywords are allowed")
        return value

    @classmethod
    def from_settings(cls, settings: UserSettings) -> WorkspacePreferences:
        return cls(
            followed_companies=list(settings.followed_companies),
            followed_keywords=list(settings.followed_keywords),
            blocked_companies=list(settings.blocked_companies),
            dedup_threshold=settings.dedup_threshold,
        )

    @property
    def query(self) -> QueryPreferences:
        return QueryPreferences(
            companies=tuple(self.followed_companies[:MAX_FOLLOWED_COMPANIES]),
            keywords=tuple(self.followed_keywords[:MAX_FOLLOWED_KEYWORDS]),
        )

    def blocks(self, company: str) -> bool:
        blocked = {_company_key(entry) for entry in self.blocked_companies}
        return _company_key(company) in blocked


class OnboardingPatch(BaseModel):
    """Partial onboarding update; omitted fields keep their stored values."""

    model_config = ConfigDict(extra="forbid")

    initialized: StrictBool | None = None
    completed_steps: list[StepId] | None = None
    skipped_steps: list[StepId] | None = None
    llm_provider: LlmProvider | None = None
    llm_model: str | None = None

    @field_validator("completed_steps", "skipped_steps")
    @classmethod
    def _unique_steps(cls, value: list[StepId] | None) -> list[StepId] | None:
        if value is not None and len(set(value)) != len(value):
            raise ValueError("steps must be unique")
        return value

    @field_validator("llm_model")
    @classmethod
    def _validate_model(cls, value: str | None) -> str | None:
        return OnboardingState._validate_model(value)


class SettingsPatch(BaseModel):
    """The only writable surface. Unknown fields and sources are rejected."""

    model_config = ConfigDict(extra="forbid")

    sources: dict[str, StrictBool] | None = None
    dedup_threshold: Threshold | None = None
    followed_companies: list[str] | None = None
    followed_keywords: list[str] | None = None
    blocked_companies: list[str] | None = None
    auto_pipeline: StrictBool | None = None
    onboarding: OnboardingPatch | None = None

    @field_validator("sources")
    @classmethod
    def _known_sources(cls, value: dict[str, bool] | None) -> dict[str, bool] | None:
        if value is None:
            return None
        unknown = set(value) - set(SOURCE_NAMES)
        if unknown:
            raise ValueError(f"unknown source: {sorted(unknown)[0]}")
        return value

    @field_validator("dedup_threshold", mode="before")
    @classmethod
    def _threshold_is_a_number(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_threshold(value)

    @field_validator("followed_companies", "followed_keywords", "blocked_companies")
    @classmethod
    def _valid_names(cls, value: Sequence[object] | None) -> list[str] | None:
        if value is None:
            return None
        return _validate_names(value)

    @field_validator("followed_companies")
    @classmethod
    def _limit_companies(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and len(value) > MAX_FOLLOWED_COMPANIES:
            raise ValueError(f"at most {MAX_FOLLOWED_COMPANIES} followed companies are allowed")
        return value

    @field_validator("followed_keywords")
    @classmethod
    def _limit_keywords(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and len(value) > MAX_FOLLOWED_KEYWORDS:
            raise ValueError(f"at most {MAX_FOLLOWED_KEYWORDS} followed keywords are allowed")
        return value


def default_settings_data_dir() -> Path:
    """The new repository's ignored per-user data directory."""

    return Path(__file__).resolve().parents[1] / "data" / "users"


def apply_patch(current: UserSettings, patch: SettingsPatch) -> UserSettings:
    """Merge an allowlisted patch into the stored document and revalidate it."""

    document: dict[str, Any] = current.model_dump(mode="python")
    changes = patch.model_dump(exclude_unset=True)

    if changes.get("sources") is not None:
        merged = dict(document["sources"])
        merged.update(changes["sources"])
        document["sources"] = merged

    if "dedup_threshold" in changes:
        document["dedup_threshold"] = (
            changes["dedup_threshold"]
            if changes["dedup_threshold"] is not None
            else DEFAULT_DEDUP_THRESHOLD
        )
    for name in ("followed_companies", "followed_keywords", "blocked_companies"):
        if name in changes:
            document[name] = changes[name] or []
    if "auto_pipeline" in changes:
        document["auto_pipeline"] = (
            changes["auto_pipeline"] if changes["auto_pipeline"] is not None else False
        )
    if changes.get("onboarding") is not None:
        merged_onboarding = dict(document["onboarding"])
        merged_onboarding.update(changes["onboarding"])
        document["onboarding"] = merged_onboarding
    if document["onboarding"].get("llm_provider") in (None, "none"):
        document["onboarding"]["llm_model"] = None

    return UserSettings.model_validate(document)


def _validate_user_id(user_id: object) -> UUID:
    if not isinstance(user_id, UUID):
        raise UnsafeSettingsPath("user id must be a UUID")
    return user_id


def _user_directory(data_dir: Path, user_id: object) -> Path:
    base = Path(os.path.abspath(data_dir))
    if base.is_symlink():
        raise UnsafeSettingsPath("data directory must not be a symlink")
    identifier = _validate_user_id(user_id)
    directory = base / str(identifier)
    if directory.is_symlink():
        raise UnsafeSettingsPath("settings directory must not be a symlink")
    return directory


def _ensure_user_directory(data_dir: Path, user_id: object) -> Path:
    base = Path(os.path.abspath(data_dir))
    if base.is_symlink():
        raise UnsafeSettingsPath("data directory must not be a symlink")
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = _user_directory(base, user_id)
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise UnsafeSettingsPath("settings directory must not be a symlink")
    if os.path.commonpath([str(base.resolve()), str(directory.resolve())]) != str(base.resolve()):
        raise UnsafeSettingsPath("settings path leaves the data directory")
    return directory


def _atomic_write_bytes(data_dir: Path, user_id: object, payload: bytes) -> None:
    directory = _ensure_user_directory(data_dir, user_id)
    target = directory / MIRROR_FILE_NAME
    if target.is_symlink():
        raise UnsafeSettingsPath("settings mirror must not be a symlink")
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".settings-", suffix=".tmp")
    try:
        handle = os.fdopen(descriptor, "wb")
    except BaseException:
        os.close(descriptor)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
    try:
        with handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        directory_descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def _atomic_write_json(data_dir: Path, user_id: object, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    _atomic_write_bytes(data_dir, user_id, encoded.encode("utf-8"))


class SettingsStore:
    """Database-backed per-user settings with an atomic JSON mirror."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = Path(data_dir)
        if self._data_dir.is_symlink():
            raise UnsafeSettingsPath("data directory must not be a symlink")

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    def mirror_path(self, user_id: UUID) -> Path:
        return _user_directory(self._data_dir, user_id) / MIRROR_FILE_NAME

    async def get(self, user_id: UUID) -> UserSettings:
        identifier = _validate_user_id(user_id)
        committed = await self._read_committed(identifier)
        return committed if committed is not None else UserSettings()

    async def update(self, user_id: UUID, patch: SettingsPatch) -> UserSettings:
        identifier = _validate_user_id(user_id)
        try:
            async with session_scope(user_id=identifier) as session:
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:user_id))"),
                    {"user_id": str(identifier)},
                )
                row = await session.get(UserSettingsRow, identifier)
                current = (
                    UserSettings() if row is None else UserSettings.model_validate(row.document)
                )
                updated = apply_patch(current, patch)
                document = updated.model_dump(mode="json")
                statement = pg_insert(UserSettingsRow).values(user_id=identifier, document=document)
                statement = statement.on_conflict_do_update(
                    index_elements=["user_id"],
                    set_={"document": document, "updated_at": func.now()},
                )
                await session.execute(statement)
                _atomic_write_json(self._data_dir, identifier, document)
                return updated
        except BaseException:
            await self._restore_from_database(identifier)
            raise

    async def _read_committed(self, user_id: UUID) -> UserSettings | None:
        async with session_scope(user_id=user_id) as session:
            row = await session.get(UserSettingsRow, user_id)
            if row is None:
                return None
            return UserSettings.model_validate(row.document)

    async def _restore_from_database(self, user_id: UUID) -> None:
        """Make the mirror match the currently committed row after any failure.

        The failed transaction is already rolled back. A fresh transaction takes
        the same per-user advisory lock, reads the current committed row, and
        writes or removes the mirror before releasing that lock, so a concurrent
        writer cannot commit between the read and the mirror operation.
        """

        try:
            async with session_scope(user_id=user_id) as session:
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:user_id))"),
                    {"user_id": str(user_id)},
                )
                row = await session.get(UserSettingsRow, user_id)
                if row is None:
                    self._remove_mirror(user_id)
                else:
                    committed = UserSettings.model_validate(row.document)
                    _atomic_write_json(self._data_dir, user_id, committed.model_dump(mode="json"))
        except BaseException:
            logger.warning("settings mirror restore failed; the database remains authoritative")

    def _remove_mirror(self, user_id: UUID) -> None:
        target = _user_directory(self._data_dir, user_id) / MIRROR_FILE_NAME
        if target.is_symlink():
            raise UnsafeSettingsPath("settings mirror must not be a symlink")
        target.unlink(missing_ok=True)
