"""Canonical job postings and per-user action state.

A posting is a shared, source-attributed record of one public job. Normalization
is deliberately strict: it rejects insecure or malformed URLs, too-short
descriptions, impossible salary ranges, unsupported work types, malformed
currency and timezone-less dates instead of storing a half-valid row. The work
type stays ``None`` when the source does not state one; no mode is invented. The
identity used for deduplication is derived only from canonical source, source
job id, company and title text, so presentation-only differences (Unicode
compatibility forms, case and whitespace) and sparse later observations of
mutable location or work mode cannot create a second copy. It is never random.

``UserJobState`` is the per-user pivot over a canonical posting: one of the
declared actions plus an archive flag that is independent of that action. It
does not describe discovery lifecycle, ingestion or scoring.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

JobAction = Literal["open", "saved", "applied", "interview", "offer", "rejected", "skipped"]
WorkType = Literal["onsite", "hybrid", "remote"]
SalaryPeriod = Literal["year", "month", "hour", "day"]

JOB_ACTIONS: tuple[JobAction, ...] = (
    "open",
    "saved",
    "applied",
    "interview",
    "offer",
    "rejected",
    "skipped",
)
WORK_TYPES: tuple[WorkType, ...] = ("onsite", "hybrid", "remote")
MIN_DESCRIPTION_CHARS = 10
MAX_SOURCE_JOB_ID_LENGTH = 255
MAX_SALARY = Decimal("9999999999.99")

_WHITESPACE = re.compile(r"\s+")
_SOURCE_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")
_WORK_TYPE_ALIASES: dict[str, WorkType] = {
    "onsite": "onsite",
    "on site": "onsite",
    "on-site": "onsite",
    "in office": "onsite",
    "hybrid": "hybrid",
    "remote": "remote",
}
_SALARY_PERIOD_ALIASES: dict[str, SalaryPeriod] = {
    "year": "year",
    "annual": "year",
    "annually": "year",
    "month": "month",
    "monthly": "month",
    "hour": "hour",
    "hourly": "hour",
    "day": "day",
    "daily": "day",
}


def _as_text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def _normalized_text(value: object, name: str) -> str:
    text = unicodedata.normalize("NFKC", _as_text(value, name))
    canonical = _WHITESPACE.sub(" ", text).strip()
    if not canonical:
        raise ValueError(f"{name} must not be empty")
    return canonical


def identity_text(value: str | None) -> str:
    """Case/width/whitespace-insensitive text used by :func:`dedup_key`."""

    if value is None:
        return ""
    return _WHITESPACE.sub(" ", unicodedata.normalize("NFKC", value)).casefold().strip()


def _canonical_url(value: object) -> str:
    text = _as_text(value, "url")
    if any(character.isspace() or ord(character) < 32 for character in text):
        raise ValueError("url must not contain whitespace or control characters")
    candidate = unicodedata.normalize("NFKC", text).strip()
    parts = urlsplit(candidate)
    scheme = parts.scheme.casefold()
    if scheme not in {"http", "https"}:
        raise ValueError("url must use http or https")
    if not parts.netloc or not parts.hostname:
        raise ValueError("url must name a host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("url must not embed credentials")
    try:
        port = parts.port
    except ValueError as error:
        raise ValueError("url port is invalid") from error
    host = parts.hostname.casefold()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    return urlunsplit((scheme, netloc, parts.path, parts.query, ""))


def _canonical_source(value: object) -> str:
    text = unicodedata.normalize("NFKC", _as_text(value, "source")).strip().casefold()
    if not _SOURCE_PATTERN.fullmatch(text):
        raise ValueError("source must be a lowercase slug")
    return text


def _canonical_work_type(value: object) -> WorkType | None:
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", _as_text(value, "work type")).strip().casefold()
    canonical = _WORK_TYPE_ALIASES.get(_WHITESPACE.sub(" ", text))
    if canonical is None:
        raise ValueError("work type must be onsite, hybrid or remote")
    return canonical


def _canonical_money(value: object, name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number")
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError) as error:
        raise ValueError(f"{name} must be a number") from error
    if not amount.is_finite() or amount <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    if amount > MAX_SALARY:
        raise ValueError(f"{name} exceeds the numeric(12,2) range")
    return amount


def _canonical_currency(value: object) -> str | None:
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", _as_text(value, "salary currency")).strip()
    canonical = text.upper()
    if not _CURRENCY_PATTERN.fullmatch(canonical):
        raise ValueError("salary currency must be a three-letter code")
    return canonical


def _canonical_period(value: object) -> SalaryPeriod | None:
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", _as_text(value, "salary period")).strip().casefold()
    canonical = _SALARY_PERIOD_ALIASES.get(_WHITESPACE.sub(" ", text))
    if canonical is None:
        raise ValueError("salary period must be year, month, hour or day")
    return canonical


def _canonical_datetime(value: object, name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ValueError(f"{name} must be an ISO 8601 timestamp")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return value.astimezone(UTC)


class JobPosting(BaseModel):
    """One canonical, shared job posting with its original source attribution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str = Field(max_length=64)
    source_job_id: str | None = Field(default=None, max_length=MAX_SOURCE_JOB_ID_LENGTH)
    url: str
    title: str
    company: str
    location: str | None = None
    work_type: WorkType | None = None
    salary_min: Decimal | None = None
    salary_max: Decimal | None = None
    salary_currency: str | None = None
    salary_period: SalaryPeriod | None = None
    keywords: tuple[str, ...] = ()
    description: str
    attribution: str
    posted_at: datetime | None = None
    collected_at: datetime
    first_seen_at: datetime
    last_seen_at: datetime

    @field_validator("source", mode="before")
    @classmethod
    def _source(cls, value: object) -> str:
        return _canonical_source(value)

    @field_validator("source_job_id", mode="before")
    @classmethod
    def _source_job_id(cls, value: object) -> str | None:
        if value is None:
            return None
        text = unicodedata.normalize("NFKC", _as_text(value, "source job id")).strip()
        if not text:
            return None
        if len(text) > MAX_SOURCE_JOB_ID_LENGTH:
            raise ValueError("source job id is too long")
        return text

    @field_validator("url", mode="before")
    @classmethod
    def _url(cls, value: object) -> str:
        return _canonical_url(value)

    @field_validator("title", "company", "attribution", mode="before")
    @classmethod
    def _display_text(cls, value: object) -> str:
        return _normalized_text(value, "display text")

    @field_validator("location", mode="before")
    @classmethod
    def _location(cls, value: object) -> str | None:
        if value is None:
            return None
        text = unicodedata.normalize("NFKC", _as_text(value, "location"))
        canonical = _WHITESPACE.sub(" ", text).strip()
        return canonical or None

    @field_validator("work_type", mode="before")
    @classmethod
    def _work_type(cls, value: object) -> WorkType | None:
        return _canonical_work_type(value)

    @field_validator("salary_min", "salary_max", mode="before")
    @classmethod
    def _salary(cls, value: object) -> Decimal | None:
        return _canonical_money(value, "salary")

    @field_validator("salary_currency", mode="before")
    @classmethod
    def _currency(cls, value: object) -> str | None:
        return _canonical_currency(value)

    @field_validator("salary_period", mode="before")
    @classmethod
    def _period(cls, value: object) -> SalaryPeriod | None:
        return _canonical_period(value)

    @field_validator("keywords", mode="before")
    @classmethod
    def _keywords(cls, value: object) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
            raise ValueError("keywords must be a list of strings")
        canonical: list[str] = []
        seen: set[str] = set()
        for item in value:
            keyword = _normalized_text(item, "keyword")
            marker = keyword.casefold()
            if marker in seen:
                continue
            seen.add(marker)
            canonical.append(keyword)
        return tuple(canonical)

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        canonical = unicodedata.normalize("NFKC", value).strip()
        meaningful = "".join(canonical.split())
        if len(meaningful) < MIN_DESCRIPTION_CHARS or not any(
            character.isalnum() for character in meaningful
        ):
            raise ValueError(
                f"description must contain at least {MIN_DESCRIPTION_CHARS} meaningful characters"
            )
        return canonical

    @field_validator("posted_at", "collected_at", "first_seen_at", "last_seen_at", mode="after")
    @classmethod
    def _datetime(cls, value: datetime | None) -> datetime | None:
        return _canonical_datetime(value, "timestamp")

    @model_validator(mode="after")
    def _consistent(self) -> JobPosting:
        if (
            self.salary_min is not None
            and self.salary_max is not None
            and self.salary_min > self.salary_max
        ):
            raise ValueError("salary minimum must not exceed salary maximum")
        has_salary = self.salary_min is not None or self.salary_max is not None
        if has_salary and self.salary_currency is None:
            raise ValueError("salary amounts require a currency")
        if not has_salary and self.salary_currency is not None:
            raise ValueError("salary currency requires salary amounts")
        if not has_salary and self.salary_period is not None:
            raise ValueError("salary period requires salary amounts")
        if self.first_seen_at > self.last_seen_at:
            raise ValueError("first seen must not be after last seen")
        return self


class UserJobState(BaseModel):
    """A user's action on a canonical posting plus an independent archive flag."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: JobAction = "open"
    archived: StrictBool = False


def normalize_posting(input: Mapping[str, object]) -> JobPosting:
    """Validate and canonicalize one raw posting without inventing identity."""

    if not isinstance(input, Mapping):
        raise ValueError("posting must be a mapping")
    return JobPosting.model_validate(dict(input))


def dedup_key(posting: JobPosting) -> str:
    """A stable identity for a posting across duplicate ingestion.

    Stable-id branch: when a source job id is present it is the primary
    discriminator, so only source and that id participate. Sparse observations
    and title/company corrections therefore remain the same canonical posting.
    No-id branch: without a source job id, source, company, title, location and
    work mode all participate so distinct no-id postings do not collapse
    together. Presentation-only differences are removed with NFKC, casefolding
    and whitespace collapsing.
    """

    parts: tuple[str, ...]
    if posting.source_job_id is not None:
        parts = (
            identity_text(posting.source),
            identity_text(posting.source_job_id),
        )
    else:
        parts = (
            identity_text(posting.source),
            identity_text(posting.company),
            identity_text(posting.title),
            identity_text(posting.location),
            identity_text(posting.work_type),
        )
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
