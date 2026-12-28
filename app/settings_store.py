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
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import parse_qsl, quote, urlencode
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.pack_subscription import PackSubscription
from app.tables.settings import UserSettingsRow
from domain.job_query import DEFAULT_PAGE_SIZE, DEFAULT_SORT, JobFilter
from domain.sources.airtable import is_shared_view_url
from domain.sources.base import web_url
from domain.sources.registry import adapter_names, get_adapter, list_adapters, needs_boards

# Selectable in onboarding/MCP. Dispatch and flags derive from the registry
# (which also knows the feed-board Airtable); this list deliberately excludes
# it, matching the onboarding and MCP contract.
SourceName = Literal[
    "greenhouse", "lever", "ashby", "remoteok", "smartrecruiters", "workable", "rippling"
]
StepId = Literal["profile", "sources", "ai"]
LlmProvider = Literal["none", "ollama", "openai", "anthropic", "google"]
ExperienceMode = Literal["guided", "standard", "power"]

SOURCE_NAMES: tuple[str, ...] = (
    "greenhouse",
    "lever",
    "ashby",
    "remoteok",
    "smartrecruiters",
    "workable",
    "rippling",
)
STEP_NAMES: tuple[str, ...] = ("profile", "sources", "ai")
LLM_PROVIDERS: tuple[str, ...] = ("none", "ollama", "openai", "anthropic", "google")
EXPERIENCE_MODES: tuple[str, ...] = ("guided", "standard", "power")
DEFAULT_DEDUP_THRESHOLD = 0.97
MIN_DEDUP_THRESHOLD = 0.97
MAX_NAME_LENGTH = 200
MAX_NAMES = 200
MAX_FOLLOWED_COMPANIES = 3
MAX_FOLLOWED_KEYWORDS = 5
MAX_SAVED_VIEWS = 50
MAX_SAVED_VIEW_NAME_LENGTH = 100
MAX_QUERY_LENGTH = 2048
MAX_BOARD_TOKENS = 20
BOARD_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
MIRROR_FILE_NAME = "settings.json"

_WHITESPACE = re.compile(r"\s+")
_BAD_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
_SAVED_QUERY_FIELDS: tuple[str, ...] = (
    "q",
    "role",
    "company",
    "source",
    "work_type",
    "location",
    "posted_from",
    "posted_to",
    "collected_from",
    "collected_to",
    "action",
    "archived",
    "closed",
    "min_score",
    "max_score",
    "sort",
    "direction",
    "page",
    "page_size",
)

logger = logging.getLogger("hireex.settings")

DEFAULT_SCORE_LIMIT = 20
MAX_SCORE_LIMIT = 1000

Threshold = Annotated[
    float,
    Field(ge=MIN_DEDUP_THRESHOLD, le=1.0, allow_inf_nan=False),
]


class UnsafeSettingsPath(RuntimeError):
    """The mirror path would leave the data directory or cross a symlink."""


class SourceBoardsConflict(ValueError):
    """Source boards changed after the editor loaded them."""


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


class DuplicateSavedViewName(ValueError):
    """A saved view with the same trimmed name already exists for this user."""


class SavedViewQuotaExceeded(ValueError):
    """The per-user saved-view quota is already full."""


class UnknownSavedView(LookupError):
    """No saved view with that id exists in this user's document."""


def _contains_control(value: str) -> bool:
    return any(ord(character) < 32 or 127 <= ord(character) <= 159 for character in value)


def _validate_view_name(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("saved view name must be a string")
    name = value.strip()
    if not name:
        raise ValueError("saved view name must be non-empty")
    if len(name) > MAX_SAVED_VIEW_NAME_LENGTH:
        raise ValueError(f"saved view name must be at most {MAX_SAVED_VIEW_NAME_LENGTH} characters")
    if _contains_control(name):
        raise ValueError("saved view name must not contain control characters")
    return name


def canonical_saved_query(value: object) -> str:
    """Validate a job-list query string and return its one canonical spelling.

    Only the public ``JobFilter`` parameters are accepted, each at most once.
    Values are parsed and bounded by ``JobFilter`` itself, so unknown fields,
    invalid enums, out-of-range scores/pages, inverted date ranges and control
    data are rejected. Defaults (``sort=recent``, ``page=1``, ``page_size=20``)
    are omitted, key order is fixed and values are percent-encoded, so equal
    filters share one deterministic string.
    """

    if not isinstance(value, str):
        raise ValueError("saved view query must be a string")
    if len(value) > MAX_QUERY_LENGTH:
        raise ValueError(f"saved view query must be at most {MAX_QUERY_LENGTH} characters")
    if _contains_control(value):
        raise ValueError("saved view query must not contain control characters")
    if _BAD_PERCENT.search(value):
        raise ValueError("saved view query contains a malformed percent escape")
    try:
        pairs = parse_qsl(
            value,
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=len(_SAVED_QUERY_FIELDS),
        )
    except ValueError:
        raise ValueError("saved view query is malformed") from None

    params: dict[str, object] = {}
    for key, item in pairs:
        if key not in _SAVED_QUERY_FIELDS:
            raise ValueError(f"unsupported saved view query parameter: {key}")
        if key in params:
            raise ValueError(f"duplicate saved view query parameter: {key}")
        if key in ("archived", "closed"):
            if item not in ("true", "false"):
                raise ValueError(f"{key} must be true or false")
            params[key] = item == "true"
        else:
            params[key] = item

    filter = JobFilter.model_validate(params)
    output: list[tuple[str, str]] = []
    for key in _SAVED_QUERY_FIELDS:
        item = getattr(filter, key)
        if item is None:
            continue
        if key == "sort" and item == DEFAULT_SORT:
            continue
        if key == "page" and item == 1:
            continue
        if key == "page_size" and item == DEFAULT_PAGE_SIZE:
            continue
        if isinstance(item, bool):
            rendered = "true" if item else "false"
        elif isinstance(item, datetime):
            rendered = item.isoformat()
        elif isinstance(item, float):
            rendered = repr(item)
        else:
            rendered = str(item)
        output.append((key, rendered))
    canonical = urlencode(output, quote_via=quote, safe="")
    if len(canonical) > MAX_QUERY_LENGTH:
        raise ValueError(f"saved view query must be at most {MAX_QUERY_LENGTH} characters")
    return canonical


class SavedView(BaseModel):
    """One named, validated job filter owned by exactly one user."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    name: str
    query: str

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, value: object) -> str:
        return _validate_view_name(value)

    @field_validator("query", mode="before")
    @classmethod
    def _query(cls, value: object) -> str:
        return canonical_saved_query(value)


class SourceFlags(BaseModel):
    """Every registered public source adapter; each starts at its registry default.

    The declared fields are the built-ins; adapters registered later through
    ``domain.sources.registry`` are kept as validated extras, so adding a source
    never requires editing this model. Every registered source gets a flag, at
    its registry default when the stored document does not name it. A stored
    document naming a source that is no longer registered is read with that key
    dropped, while a settings patch naming an unregistered source is rejected
    before it reaches this model.
    """

    model_config = ConfigDict(extra="allow")

    greenhouse: StrictBool = False
    lever: StrictBool = False
    ashby: StrictBool = False
    remoteok: StrictBool = False
    smartrecruiters: StrictBool = False
    workable: StrictBool = False
    rippling: StrictBool = False

    @model_validator(mode="before")
    @classmethod
    def _registered_sources(cls, data: object) -> object:
        if not isinstance(data, Mapping):
            return data
        values = dict(data)
        declared = frozenset(cls.model_fields)
        for entry in list_adapters():
            values.setdefault(entry.name, entry.enabled_by_default)
        for name in tuple(values):
            if name in declared:
                continue
            if get_adapter(name) is None:
                del values[name]
                continue
            if not isinstance(values[name], bool):
                raise ValueError(f"source {name} must be a boolean")
        return values


class SourceBoards(BaseModel):
    """Explicit ATS board tokens per source; every source starts empty.

    A board token is what the employer published in its careers URL, never a
    guess derived from a company name: enumerating boards would turn a personal
    workspace into a crawler.

    The declared fields are the built-ins that take boards; adapters
    registered later through ``domain.sources.registry`` are kept as validated
    extras, so adding a source never requires editing this model. Every
    board-taking registered source gets a list, empty when the stored document
    does not name it. A stored document naming a source that no longer takes
    boards is read with that key dropped, while a settings patch naming a
    source without boards is rejected before it reaches this model (see
    ``SettingsPatch``). Slug lists reuse ``BOARD_TOKEN``; feed lists reuse
    ``is_shared_view_url`` for Airtable and ``web_url`` for a generic feed,
    so each adapter validates its boards the way its fetch does.
    """

    model_config = ConfigDict(extra="allow")

    greenhouse: list[str] = Field(default_factory=list)
    lever: list[str] = Field(default_factory=list)
    ashby: list[str] = Field(default_factory=list)
    smartrecruiters: list[str] = Field(default_factory=list)
    workable: list[str] = Field(default_factory=list)
    rippling: list[str] = Field(default_factory=list)
    airtable: list[str] = Field(default_factory=list)

    @field_validator("greenhouse", "lever", "ashby", "smartrecruiters", "workable", "rippling")
    @classmethod
    def _valid_tokens(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_BOARD_TOKENS:
            raise ValueError("too many board tokens")
        for token in value:
            if not isinstance(token, str) or not BOARD_TOKEN.fullmatch(token):
                raise ValueError("board token is malformed")
        if len(set(value)) != len(value):
            raise ValueError("board tokens must be unique")
        return value

    @field_validator("airtable")
    @classmethod
    def _valid_view_urls(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_BOARD_TOKENS:
            raise ValueError("too many board URLs")
        for url in value:
            if not isinstance(url, str) or not is_shared_view_url(url):
                raise ValueError("airtable shared view URL is malformed")
        if len(set(value)) != len(value):
            raise ValueError("airtable shared view URLs must be unique")
        return value

    @model_validator(mode="before")
    @classmethod
    def _registered_boards(cls, data: object) -> object:
        if not isinstance(data, Mapping):
            return data
        values = dict(data)
        board_names = {entry.name for entry in list_adapters() if needs_boards(entry)}
        for name in tuple(values):
            if name not in board_names:
                del values[name]
        return values

    @model_validator(mode="after")
    def _valid_extra_boards(self) -> SourceBoards:
        declared = frozenset(type(self).model_fields)
        for name, value in self.model_dump().items():
            if name in declared:
                continue
            entry = get_adapter(name)
            if entry is None:
                raise ValueError(f"unknown source: {name}")
            if not isinstance(value, list):
                raise ValueError(f"source {name} boards must be a list of strings")
            if len(value) > MAX_BOARD_TOKENS:
                if entry.feed_boards:
                    raise ValueError("too many board feeds")
                raise ValueError("too many board tokens")
            for token in value:
                if not isinstance(token, str):
                    raise ValueError(f"source {name} boards must be strings")
                if entry.feed_boards:
                    if web_url(token) is None:
                        raise ValueError("board feed is malformed")
                elif entry.slug_pattern is None or not re.fullmatch(entry.slug_pattern, token):
                    raise ValueError("board token is malformed")
            if len(set(value)) != len(value):
                if entry.feed_boards:
                    raise ValueError("board feeds must be unique")
                raise ValueError("board tokens must be unique")
        return self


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
    source_boards: SourceBoards = Field(default_factory=SourceBoards)
    dedup_threshold: Threshold = DEFAULT_DEDUP_THRESHOLD
    followed_companies: list[str] = Field(default_factory=list)
    followed_keywords: list[str] = Field(default_factory=list)
    blocked_companies: list[str] = Field(default_factory=list)
    auto_pipeline: StrictBool = False
    score_limit: int = Field(default=DEFAULT_SCORE_LIMIT, ge=0, le=MAX_SCORE_LIMIT)
    onboarding: OnboardingState = Field(default_factory=OnboardingState)
    saved_views: list[SavedView] = Field(default_factory=list)
    experience_mode: ExperienceMode = "standard"
    pack_subscription: PackSubscription | None = None

    @model_validator(mode="after")
    def _registered_board_defaults(self) -> UserSettings:
        # Only a complete settings document fills missing board lists. Doing
        # this in SourceBoards itself would turn a partial SettingsPatch into
        # explicit clears of every omitted board.
        boards = self.source_boards.model_dump()
        defaults: dict[str, list[str]] = {
            entry.name: [] for entry in list_adapters() if needs_boards(entry)
        }
        if defaults.keys() - boards.keys():
            self.source_boards = SourceBoards.model_validate(defaults | boards)
        return self

    @field_validator("saved_views")
    @classmethod
    def _bounded_views(cls, value: list[SavedView]) -> list[SavedView]:
        if len(value) > MAX_SAVED_VIEWS:
            raise ValueError(f"at most {MAX_SAVED_VIEWS} saved views are allowed")
        names = [view.name for view in value]
        if len(set(names)) != len(names):
            raise ValueError("saved view names must be unique")
        identifiers = [view.id for view in value]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("saved view ids must be unique")
        return value

    @field_validator("dedup_threshold", mode="before")
    @classmethod
    def _threshold_is_a_number(cls, value: object) -> object:
        return _validate_threshold(value)

    @field_validator("followed_companies", "followed_keywords", "blocked_companies")
    @classmethod
    def _valid_names(cls, value: Sequence[object]) -> list[str]:
        return _validate_names(value)

    @field_validator("score_limit", mode="before")
    @classmethod
    def _score_limit_is_nonneg_int(cls, value: object) -> object:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("score_limit must be an integer between 0 and 1000")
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
    source_boards: SourceBoards | None = None
    source_board_baseline: SourceBoards | None = None
    dedup_threshold: Threshold | None = None
    followed_companies: list[str] | None = None
    followed_keywords: list[str] | None = None
    blocked_companies: list[str] | None = None
    auto_pipeline: StrictBool | None = None
    score_limit: int | None = Field(default=None, ge=0, le=MAX_SCORE_LIMIT)
    onboarding: OnboardingPatch | None = None
    saved_views: list[SavedView] | None = None
    experience_mode: ExperienceMode | None = None

    @field_validator("experience_mode", mode="before")
    @classmethod
    def _experience_mode_is_not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError(
                "experience_mode must not be null; omit the field to preserve the current mode"
            )
        return value

    @field_validator("sources")
    @classmethod
    def _known_sources(cls, value: dict[str, bool] | None) -> dict[str, bool] | None:
        if value is None:
            return None
        unknown = set(value) - set(adapter_names())
        if unknown:
            raise ValueError(f"unknown source: {sorted(unknown)[0]}")
        return value

    @field_validator("source_boards", "source_board_baseline", mode="before")
    @classmethod
    def _known_boards(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, SourceBoards):
            return value
        if not isinstance(value, Mapping):
            return value
        board_names = {entry.name for entry in list_adapters() if needs_boards(entry)}
        unknown = set(value) - board_names
        if unknown:
            raise ValueError(f"unknown source: {sorted(unknown)[0]}")
        return value

    @field_validator("dedup_threshold", mode="before")
    @classmethod
    def _threshold_is_a_number(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_threshold(value)

    @field_validator("score_limit", mode="before")
    @classmethod
    def _score_limit_is_int(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("score_limit must be an integer between 0 and 1000")
        return value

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
        if subscription := document["pack_subscription"]:
            subscription["managed_source_flags"] = [
                name
                for name in subscription["managed_source_flags"]
                if name not in changes["sources"]
            ]

    if changes.get("source_boards") is not None:
        merged_boards = dict(document.get("source_boards") or {})
        baseline = changes.get("source_board_baseline")
        if baseline is not None and any(
            merged_boards.get(name, []) != baseline.get(name) for name in changes["source_boards"]
        ):
            raise SourceBoardsConflict(
                "Source boards changed. Review the latest boards and save again."
            )
        for name, tokens in changes["source_boards"].items():
            merged_boards[name] = tokens
            if subscription := document["pack_subscription"]:
                managed = subscription["managed_boards"]
                retained = [slug for slug in managed.get(name, []) if slug in tokens]
                if retained:
                    managed[name] = retained
                else:
                    managed.pop(name, None)
        document["source_boards"] = merged_boards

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
    if "score_limit" in changes:
        document["score_limit"] = (
            changes["score_limit"] if changes["score_limit"] is not None else DEFAULT_SCORE_LIMIT
        )
    if changes.get("onboarding") is not None:
        merged_onboarding = dict(document["onboarding"])
        merged_onboarding.update(changes["onboarding"])
        document["onboarding"] = merged_onboarding
    if "saved_views" in changes:
        document["saved_views"] = changes["saved_views"] or []
    if "experience_mode" in changes:
        document["experience_mode"] = changes["experience_mode"]
    if document["onboarding"].get("llm_provider") in (None, "none"):
        document["onboarding"]["llm_model"] = None

    return UserSettings.model_validate(document)


def add_saved_view(current: UserSettings, name: str, query: str) -> UserSettings:
    """Append a validated view, rejecting a duplicate name or a full quota."""

    view = SavedView(id=uuid4(), name=name, query=query)
    if any(existing.name == view.name for existing in current.saved_views):
        raise DuplicateSavedViewName(view.name)
    if len(current.saved_views) >= MAX_SAVED_VIEWS:
        raise SavedViewQuotaExceeded(view.name)
    document = current.model_dump(mode="python")
    document["saved_views"] = [*document["saved_views"], view.model_dump(mode="python")]
    return UserSettings.model_validate(document)


def remove_saved_view(current: UserSettings, view_id: UUID) -> UserSettings:
    """Delete one view, raising :class:`UnknownSavedView` when it is absent."""

    remaining = [view for view in current.saved_views if view.id != view_id]
    if len(remaining) == len(current.saved_views):
        raise UnknownSavedView(str(view_id))
    document = current.model_dump(mode="python")
    document["saved_views"] = [view.model_dump(mode="python") for view in remaining]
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
        return await self.mutate(user_id, lambda current: apply_patch(current, patch))

    async def mutate(
        self,
        user_id: UUID,
        mutator: Callable[[UserSettings], UserSettings],
        *,
        skip_unchanged: bool = False,
    ) -> UserSettings:
        """Apply a delta to the committed document under the per-user lock.

        The callback receives the current committed settings inside the same
        transaction and advisory lock that persists its result, so a read-merge-
        write cannot overwrite a concurrent update. The callback must return a
        validated :class:`UserSettings`; the result is written to PostgreSQL and
        mirrored atomically before commit, with the same failure restoration as
        :meth:`update`.
        ``skip_unchanged`` saves no row or mirror when the callback leaves settings intact.
        """

        async def change(_session: AsyncSession, current: UserSettings) -> UserSettings:
            return mutator(current)

        return await self.mutate_in_transaction(user_id, change, skip_unchanged=skip_unchanged)

    async def mutate_in_transaction(
        self,
        user_id: UUID,
        mutator: Callable[[AsyncSession, UserSettings], Awaitable[UserSettings]],
        *,
        skip_unchanged: bool = False,
    ) -> UserSettings:
        """Apply user-scoped database changes and settings in the same transaction."""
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
                updated = await mutator(session, current)
                if not isinstance(updated, UserSettings):
                    raise TypeError("settings mutator must return UserSettings")
                if skip_unchanged and updated == current:
                    return updated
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
