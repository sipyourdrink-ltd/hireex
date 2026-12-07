"""Typed candidate profile and private-data stripping.

The profile is deliberately smaller than a CV. It carries only the fields the
product may store and edit: identity labels, target roles and locations, work
modes, skills, compensation expectations, equity, and dealbreakers. Health,
psychological, and personality material is never part of the model, so it cannot
reach the database, a mirror file, a backup, a log line, or an API response even
when an import or an old document contains it.

:func:`sanitize_profile` walks the whole input recursively, drops any mapping key
that names a private section or trait (at any depth), flattens the supported
container sections, and validates the result as :class:`CandidateProfile`.
Unknown keys are ignored rather than rejected so a richer source document cannot
smuggle private values into storage through an unrecognized field.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

WorkMode = Literal["remote", "hybrid", "onsite"]
SalaryPeriod = Literal["year", "month", "hour"]
Seniority = Literal[
    "intern",
    "junior",
    "mid",
    "senior",
    "lead",
    "principal",
    "director",
    "executive",
]
WORK_MODES: tuple[str, ...] = ("remote", "hybrid", "onsite")
SALARY_PERIODS: tuple[str, ...] = ("year", "month", "hour")
SENIORITIES: tuple[str, ...] = (
    "intern",
    "junior",
    "mid",
    "senior",
    "lead",
    "principal",
    "director",
    "executive",
)
MAX_NAME_LENGTH = 200
MAX_TEXT_LENGTH = 4000
MAX_LIST_ITEMS = 100
MAX_NESTING_DEPTH = 32
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")

PROFILE_FIELDS: tuple[str, ...] = (
    "full_name",
    "headline",
    "seniority",
    "role_titles",
    "locations",
    "work_modes",
    "skills",
    "summary",
    "salary",
    "equity",
    "dealbreakers",
)
_LIST_FIELDS: tuple[str, ...] = (
    "role_titles",
    "locations",
    "work_modes",
    "skills",
    "dealbreakers",
)
_TEXT_FIELDS: tuple[str, ...] = ("full_name", "headline", "summary")

# Keys that name health, psychological, or personality material. A key is
# private when it equals one of these or is composed of underscore-separated
# tokens that include one (so ``mental_health`` and ``health_status`` match while
# ``healthcare`` does not).
_PRIVATE_TOKENS: frozenset[str] = frozenset(
    {
        "health",
        "healthcare_history",
        "health_conditions",
        "medical",
        "medical_history",
        "medication",
        "medications",
        "prescription",
        "prescriptions",
        "diagnosis",
        "diagnoses",
        "disability",
        "disabilities",
        "mental",
        "mental_health",
        "psychological",
        "psychology",
        "psychiatric",
        "psychiatry",
        "psych",
        "psych_traits",
        "personality",
        "personality_traits",
        "traits",
        "therapy",
        "therapist",
        "wellbeing",
        "wellness",
        "mood",
        "emotions",
        "emotional",
        "emotional_state",
        "cognitive",
        "cognitive_profile",
        "neurodivergent",
        "neurodiversity",
        "adhd",
        "add",
        "autism",
        "asd",
        "aspergers",
        "anxiety",
        "depression",
        "bipolar",
        "ptsd",
        "ocd",
        "trauma",
        "stress",
        "stress_tolerance",
        "medications_list",
        "health_status",
    }
)
# Containers whose known children are hoisted into the flat profile.
_CONTAINER_KEYS: tuple[str, ...] = (
    "basics",
    "profile",
    "candidate",
    "preferences",
    "job_preferences",
    "compensation",
)
_SALARY_KEYS: tuple[str, ...] = ("minimum", "maximum", "currency", "period")
_EQUITY_KEYS: tuple[str, ...] = ("minimum_percent", "required")


def _normalize_key(key: str) -> str:
    return "_".join(part for part in re.split(r"[\s-]+", key.strip().lower()) if part)


def _is_private_key(key: str) -> bool:
    normalized = _normalize_key(key)
    if not normalized:
        return False
    if normalized in _PRIVATE_TOKENS:
        return True
    tokens = set(normalized.split("_"))
    return bool(tokens & _PRIVATE_TOKENS)


def _validate_text(value: object, *, maximum: int, allow_newlines: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError("must be a string")
    if not value or value != value.strip():
        raise ValueError("must be non-empty without surrounding whitespace")
    if len(value) > maximum:
        raise ValueError(f"must be at most {maximum} characters")
    allowed_controls = {"\n", "\t"} if allow_newlines else set()
    for character in value:
        code = ord(character)
        if (code < 32 or code == 127) and character not in allowed_controls:
            raise ValueError("must not contain control characters")
    return value


def _validate_text_list(
    value: Sequence[object], *, maximum_items: int = MAX_LIST_ITEMS
) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError("must be a list of strings")
    items: list[str] = []
    for entry in value:
        item = _validate_text(entry, maximum=MAX_NAME_LENGTH)
        if item in items:
            raise ValueError("entries must be unique")
        items.append(item)
    if len(items) > maximum_items:
        raise ValueError(f"at most {maximum_items} entries are allowed")
    return items


def _validate_currency(value: object) -> str:
    if not isinstance(value, str) or not CURRENCY_PATTERN.fullmatch(value):
        raise ValueError("currency must be three uppercase letters")
    return value


def _validate_positive_int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be a positive integer")
    if value <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _validate_percent(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("minimum_percent must be a number between 0 and 100")
    number = float(value)
    if not math.isfinite(number) or number < 0 or number > 100:
        raise ValueError("minimum_percent must be a number between 0 and 100")
    return number


class SalaryExpectation(BaseModel):
    """Salary floor and optional ceiling in one currency and period."""

    model_config = ConfigDict(extra="forbid")

    minimum: StrictInt = Field(gt=0)
    maximum: StrictInt | None = Field(default=None, gt=0)
    currency: str
    period: SalaryPeriod = "year"

    @field_validator("minimum", "maximum", mode="before")
    @classmethod
    def _positive_amount(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_positive_int(value, field="salary amount")

    @field_validator("currency")
    @classmethod
    def _currency_code(cls, value: object) -> str:
        return _validate_currency(value)

    @model_validator(mode="after")
    def _ceiling_not_below_floor(self) -> SalaryExpectation:
        if self.maximum is not None and self.maximum < self.minimum:
            raise ValueError("salary maximum must not be below the minimum")
        return self


class EquityExpectation(BaseModel):
    """Requested equity level, optionally marked as a requirement."""

    model_config = ConfigDict(extra="forbid")

    minimum_percent: float
    required: StrictBool = False

    @field_validator("minimum_percent", mode="before")
    @classmethod
    def _percent_range(cls, value: object) -> float:
        return _validate_percent(value)


class CandidateProfile(BaseModel):
    """The only stored candidate profile shape."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = None
    headline: str | None = None
    seniority: Seniority | None = None
    role_titles: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    work_modes: list[WorkMode] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    summary: str | None = None
    salary: SalaryExpectation | None = None
    equity: EquityExpectation | None = None
    dealbreakers: list[str] = Field(default_factory=list)

    @field_validator("full_name", "headline")
    @classmethod
    def _short_text(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_text(value, maximum=MAX_NAME_LENGTH)

    @field_validator("summary")
    @classmethod
    def _long_text(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_text(value, maximum=MAX_TEXT_LENGTH, allow_newlines=True)

    @field_validator("role_titles", "locations", "skills", "dealbreakers", mode="before")
    @classmethod
    def _list_of_names(cls, value: object) -> object:
        return _validate_text_list(value)  # type: ignore[arg-type]

    @field_validator("work_modes", mode="before")
    @classmethod
    def _work_modes_are_known(cls, value: object) -> object:
        modes = _validate_text_list(value)  # type: ignore[arg-type]
        unknown = [mode for mode in modes if mode not in WORK_MODES]
        if unknown:
            raise ValueError(f"unknown work mode: {unknown[0]}")
        return modes


class SalaryPatch(BaseModel):
    """Partial salary update; omitted fields keep their stored values."""

    model_config = ConfigDict(extra="forbid")

    minimum: StrictInt | None = Field(default=None, gt=0)
    maximum: StrictInt | None = Field(default=None, gt=0)
    currency: str | None = None
    period: SalaryPeriod | None = None

    @field_validator("minimum", "maximum", mode="before")
    @classmethod
    def _positive_amount(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_positive_int(value, field="salary amount")

    @field_validator("currency")
    @classmethod
    def _currency_code(cls, value: object) -> str | None:
        if value is None:
            return None
        return _validate_currency(value)

    @model_validator(mode="after")
    def _ceiling_not_below_floor(self) -> SalaryPatch:
        if self.minimum is not None and self.maximum is not None and self.maximum < self.minimum:
            raise ValueError("salary maximum must not be below the minimum")
        return self


class EquityPatch(BaseModel):
    """Partial equity update; omitted fields keep their stored values."""

    model_config = ConfigDict(extra="forbid")

    minimum_percent: float | None = None
    required: StrictBool | None = None

    @field_validator("minimum_percent", mode="before")
    @classmethod
    def _percent_range(cls, value: object) -> float | None:
        if value is None:
            return None
        return _validate_percent(value)


class ProfilePatch(BaseModel):
    """The only writable typed surface; unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = None
    headline: str | None = None
    seniority: Seniority | None = None
    role_titles: list[str] | None = None
    locations: list[str] | None = None
    work_modes: list[WorkMode] | None = None
    skills: list[str] | None = None
    summary: str | None = None
    salary: SalaryPatch | None = None
    equity: EquityPatch | None = None
    dealbreakers: list[str] | None = None
    expected_version: StrictInt | None = Field(default=None, ge=0)

    @field_validator("full_name", "headline")
    @classmethod
    def _short_text(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_text(value, maximum=MAX_NAME_LENGTH)

    @field_validator("summary")
    @classmethod
    def _long_text(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_text(value, maximum=MAX_TEXT_LENGTH, allow_newlines=True)

    @field_validator("role_titles", "locations", "skills", "dealbreakers", mode="before")
    @classmethod
    def _list_of_names(cls, value: object) -> object:
        if value is None:
            return None
        return _validate_text_list(value)  # type: ignore[arg-type]

    @field_validator("work_modes", mode="before")
    @classmethod
    def _work_modes_are_known(cls, value: object) -> object:
        if value is None:
            return None
        modes = _validate_text_list(value)  # type: ignore[arg-type]
        unknown = [mode for mode in modes if mode not in WORK_MODES]
        if unknown:
            raise ValueError(f"unknown work mode: {unknown[0]}")
        return modes


def _clean(value: object, depth: int = 0) -> object:
    if depth > MAX_NESTING_DEPTH:
        raise ValueError("profile nesting is too deep")
    if isinstance(value, Mapping):
        cleaned: dict[str, object] = {}
        for raw_key, item in value.items():
            if not isinstance(raw_key, str):
                continue
            if _is_private_key(raw_key):
                continue
            cleaned[_normalize_key(raw_key)] = _clean(item, depth + 1)
        return cleaned
    if isinstance(value, list):
        return [_clean(item, depth + 1) for item in value]
    return value


def _absorb_known(target: dict[str, object], source: Mapping[str, object]) -> None:
    for field in PROFILE_FIELDS:
        if field in source and field not in target:
            target[field] = source[field]


def _collect(mapping: Mapping[str, object]) -> dict[str, object]:
    collected: dict[str, object] = {}
    _absorb_known(collected, mapping)

    for container_key in _CONTAINER_KEYS:
        container = mapping.get(container_key)
        if not isinstance(container, Mapping):
            continue
        _absorb_known(collected, container)
        nested_salary = container.get("salary")
        if "salary" not in collected and isinstance(nested_salary, Mapping):
            collected["salary"] = nested_salary
        nested_equity = container.get("equity")
        if "equity" not in collected and isinstance(nested_equity, Mapping):
            collected["equity"] = nested_equity
        if (
            container_key == "compensation"
            and "salary" not in collected
            and any(key in container for key in _SALARY_KEYS)
        ):
            collected["salary"] = {key: container[key] for key in _SALARY_KEYS if key in container}
        if (
            container_key == "compensation"
            and "equity" not in collected
            and any(key in container for key in _EQUITY_KEYS)
        ):
            collected["equity"] = {key: container[key] for key in _EQUITY_KEYS if key in container}

    return collected


def sanitize_profile(value: Mapping[str, object]) -> CandidateProfile:
    """Return a typed profile with every private key removed at every depth."""

    if not isinstance(value, Mapping):
        raise ValueError("profile must be a mapping")
    cleaned = _clean(value)
    assert isinstance(cleaned, dict)
    return CandidateProfile.model_validate(_collect(cleaned))


def apply_profile_patch(current: CandidateProfile, patch: ProfilePatch) -> CandidateProfile:
    """Merge a typed patch into the stored profile and validate the result."""

    document: dict[str, Any] = current.model_dump(mode="python")
    changes = patch.model_dump(exclude_unset=True)
    changes.pop("expected_version", None)

    for field in ("full_name", "headline", "seniority", "summary"):
        if field in changes:
            document[field] = changes[field]
    for field in ("role_titles", "locations", "work_modes", "skills", "dealbreakers"):
        if field in changes:
            document[field] = changes[field] if changes[field] is not None else []

    if "salary" in changes:
        salary_change = changes["salary"]
        if salary_change is None:
            document["salary"] = None
        else:
            base: dict[str, Any] = dict(document["salary"] or {})
            base.update(salary_change)
            document["salary"] = base
    if "equity" in changes:
        equity_change = changes["equity"]
        if equity_change is None:
            document["equity"] = None
        else:
            base_equity: dict[str, Any] = dict(document["equity"] or {})
            base_equity.update(equity_change)
            document["equity"] = base_equity

    return CandidateProfile.model_validate(document)


def profile_diff(before: CandidateProfile, after: CandidateProfile) -> dict[str, dict[str, Any]]:
    """Return a compact per-field before/after description of real changes."""

    old = before.model_dump(mode="json")
    new = after.model_dump(mode="json")
    diff: dict[str, dict[str, Any]] = {}
    for field in PROFILE_FIELDS:
        if old[field] != new[field]:
            diff[field] = {"from": old[field], "to": new[field]}
    return diff


def _toml_string(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _toml_scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite number cannot be serialized")
        return repr(value)
    raise ValueError("unsupported TOML value")


def profile_to_toml(profile: CandidateProfile, *, version: int) -> str:
    """Serialize a sanitized profile plus its version as deterministic TOML."""

    document = profile.model_dump(mode="json")
    lines: list[str] = [f"version = {int(version)}"]
    for field in ("full_name", "headline", "seniority", "summary"):
        value = document[field]
        if value is not None:
            lines.append(f"{field} = {_toml_scalar(value)}")
    for field in ("role_titles", "locations", "work_modes", "skills", "dealbreakers"):
        values = document[field]
        rendered = ", ".join(_toml_scalar(item) for item in values)
        lines.append(f"{field} = [{rendered}]")

    salary = document["salary"]
    if salary is not None:
        lines.append("")
        lines.append("[salary]")
        lines.append(f"minimum = {_toml_scalar(salary['minimum'])}")
        if salary["maximum"] is not None:
            lines.append(f"maximum = {_toml_scalar(salary['maximum'])}")
        lines.append(f"currency = {_toml_scalar(salary['currency'])}")
        lines.append(f"period = {_toml_scalar(salary['period'])}")

    equity = document["equity"]
    if equity is not None:
        lines.append("")
        lines.append("[equity]")
        lines.append(f"minimum_percent = {_toml_scalar(equity['minimum_percent'])}")
        lines.append(f"required = {_toml_scalar(equity['required'])}")

    return "\n".join(lines) + "\n"
