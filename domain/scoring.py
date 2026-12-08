"""Deterministic job scoring contract and strict model-output parser.

The model is asked for a narrow, evidence-bound evaluation of one posting against
the caller's profile. It never sees a CV: only the sanitized profile document and
the posting's own text are placed in the prompt. Scoring requests use JSON-object
response mode and honour the caller's stored reasoning preference. The answer
must be exactly one JSON object; one code fence or surrounding prose wrapper is
stripped, while unknown fields, wrong types and out-of-range axes are refused
rather than repaired, except that numeric axes are clamped to their documented
0..10 range.

Every evidence quote must be an exact substring of the source it names
(``posting`` text or the serialized ``profile``), so a plausible-sounding but
invented quote cannot be stored. Narrative fields are scanned for language that
judges a person's worth; such output is rejected instead of persisted.

The final score is deterministic and does not depend on model prose: weighted
model-fit axes (0..100) are combined with a linear freshness decay (0..100 over
``FRESHNESS_WINDOW_DAYS`` days) as ``0.8 * fit + 0.2 * freshness``. ``raw_score``
is the model-fit axis alone, so the adjusted score can be audited separately.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from domain.llm import ModelMessage, ModelRequest, ReasoningEffort, Usage
from domain.profile import CandidateProfile

DimensionName = Literal["skills", "seniority", "location", "compensation"]
EvidenceSource = Literal["posting", "profile"]

DIMENSION_NAMES: tuple[DimensionName, ...] = (
    "skills",
    "seniority",
    "location",
    "compensation",
)
DIMENSION_WEIGHTS: dict[DimensionName, float] = {
    "skills": 0.35,
    "seniority": 0.25,
    "location": 0.20,
    "compensation": 0.20,
}
MODEL_FIT_WEIGHT = 0.8
FRESHNESS_WEIGHT = 0.2
FRESHNESS_WINDOW_DAYS = 30.0
MAX_DIMENSION = 10.0
MAX_CRITERIA = 50
MAX_EVIDENCE = 50
MAX_MISSING = 50
MAX_QUOTE_LENGTH = 1000
MAX_REASONING_LENGTH = 4000
MAX_TAILORING_LENGTH = 8000

_PERSON_WORTH_PATTERN = re.compile(
    r"\b(?:worthless|human worth|worth as a person|value as a person|"
    r"inferior person|better person|personality|mental health|"
    r"emotional stability)\b",
    re.IGNORECASE,
)


class ScoringError(Exception):
    """Base error whose message is safe to return to the caller."""


class MalformedScoreOutput(ScoringError):
    """The model answer is not the required strict, grounded JSON (502)."""


class MissingScoreModel(ScoringError):
    """No usable per-user model provider is configured (422)."""


class MissingScoreProfile(ScoringError):
    """The caller has no explicit stored profile to score against (422)."""


class UnknownScoreJob(LookupError):
    """The requested posting does not exist in the canonical corpus (404)."""

    def __init__(self, posting_id: UUID) -> None:
        super().__init__(f"job {posting_id} does not exist")
        self.posting_id = posting_id


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: EvidenceSource
    quote: str = Field(min_length=1, max_length=MAX_QUOTE_LENGTH)


class Criterion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=200)
    met: bool
    note: str = Field(default="", max_length=MAX_QUOTE_LENGTH)


class ModelScorePayload(BaseModel):
    """The exact JSON object the model must return."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    dimensions: dict[DimensionName, float]
    criteria: list[Criterion] = Field(default_factory=list, max_length=MAX_CRITERIA)
    evidence: list[Evidence] = Field(default_factory=list, max_length=MAX_EVIDENCE)
    missing_requirements: list[str] = Field(default_factory=list, max_length=MAX_MISSING)
    reasoning: str = Field(min_length=1, max_length=MAX_REASONING_LENGTH)
    tailoring: str = Field(min_length=1, max_length=MAX_TAILORING_LENGTH)

    @field_validator("dimensions")
    @classmethod
    def _all_dimensions(cls, value: dict[str, float]) -> dict[str, float]:
        missing = set(DIMENSION_NAMES) - set(value)
        if missing:
            raise ValueError(f"dimensions must include {sorted(missing)}")
        for number in value.values():
            if isinstance(number, bool) or not isinstance(number, (int, float)):
                raise ValueError("dimension values must be numbers")
            if not math.isfinite(float(number)):
                raise ValueError("dimension values must be finite")
        return value

    @field_validator("missing_requirements")
    @classmethod
    def _bounded_missing(cls, value: list[str]) -> list[str]:
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("missing requirements must be non-empty strings")
            if len(item) > MAX_QUOTE_LENGTH:
                raise ValueError("missing requirement is too long")
        return value


class ParsedScore(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dimensions: dict[str, float]
    model_fit: float
    criteria: list[Criterion]
    evidence: list[Evidence]
    missing_requirements: list[str]
    reasoning: str
    tailoring: str


class ScoreResult(BaseModel):
    """The persisted scoring result returned to the caller."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    posting_id: UUID
    score: float
    raw_score: float
    model_fit: float
    freshness: float
    criteria: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    missing_requirements: list[str]
    reasoning: str
    tailoring: str
    model: str
    provider: str
    profile_version: int
    usage: Usage
    cost_usd: Decimal | None
    created_at: datetime
    updated_at: datetime


def _number(value: float) -> float:
    return min(MAX_DIMENSION, max(0.0, float(value)))


def compute_model_fit(dimensions: Mapping[str, float]) -> float:
    """Weighted, clamped axes (0..10 each) mapped onto 0..100."""

    total = 0.0
    for name in DIMENSION_NAMES:
        if name not in dimensions:
            continue
        total += DIMENSION_WEIGHTS[name] * _number(dimensions[name])
    return round(min(100.0, max(0.0, total * 10.0)), 4)


def compute_freshness(
    posted_at: datetime | None,
    collected_at: datetime,
    *,
    now: datetime | None = None,
) -> float:
    """Linear decay from 100 (today) to 0 at the window; monotonic non-increasing."""

    reference = posted_at or collected_at
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None or reference.tzinfo is None:
        raise ValueError("freshness dates must be timezone-aware")
    age_days = (moment - reference).total_seconds() / 86400.0
    if age_days <= 0:
        return 100.0
    if age_days >= FRESHNESS_WINDOW_DAYS:
        return 0.0
    return round(100.0 * (1.0 - age_days / FRESHNESS_WINDOW_DAYS), 4)


def compute_score(model_fit: float, freshness: float) -> float:
    """Documented 0..100 combination; inputs outside the range are clamped."""

    fit = min(100.0, max(0.0, float(model_fit)))
    fresh = min(100.0, max(0.0, float(freshness)))
    return round(MODEL_FIT_WEIGHT * fit + FRESHNESS_WEIGHT * fresh, 4)


def posting_text(posting: Any) -> str:
    """The exact posting text evidence may quote: title, company, location, body."""

    parts = [
        str(getattr(posting, "title", "") or ""),
        str(getattr(posting, "company", "") or ""),
        str(getattr(posting, "location", "") or ""),
        str(getattr(posting, "description", "") or ""),
    ]
    return "\n".join(parts)


def profile_text(profile: CandidateProfile) -> str:
    return json.dumps(
        profile.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


SYSTEM_PROMPT = """You evaluate one job posting against one candidate profile.
Return exactly one JSON object and nothing else. Do not use markdown fences.
Judge only fit between the requirements and the supplied profile. Never comment on
a person's worth, personality, mental health, or emotional state.

Schema:
{
  "dimensions": {"skills": 0-10, "seniority": 0-10, "location": 0-10,
                 "compensation": 0-10},
  "criteria": [{"name": "...", "met": true, "note": "..."}],
  "evidence": [{"source": "posting" | "profile", "quote": "exact substring"}],
  "missing_requirements": ["..."],
  "reasoning": "...",
  "tailoring": "concrete application guidance"
}

Every evidence quote MUST be copied verbatim from the named source. Do not invent
quotes and do not paraphrase them inside the quote field.
"""


def build_score_request(
    profile: CandidateProfile,
    posting: Any,
    *,
    model: str | None = None,
    reasoning: ReasoningEffort = "low",
) -> ModelRequest:
    """One deterministic request carrying only the profile, posting, and model.

    ``reasoning`` defaults to ``low`` for backward compatibility; callers with a
    stored preference (``app.services.scoring.score_posting``) pass
    ``settings.reasoning`` explicitly so the saved choice is honoured.
    """

    user_content = (
        "PROFILE_JSON:\n"
        f"{profile_text(profile)}\n\n"
        "POSTING:\n"
        f"{posting_text(posting)}"
    )
    return ModelRequest(
        messages=[
            ModelMessage(role="system", content=SYSTEM_PROMPT),
            ModelMessage(role="user", content=user_content),
        ],
        model=model,
        temperature=0.0,
        max_output_tokens=4096,
        reasoning=reasoning,
        json_object_mode=True,
    )


def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant {value}")


def _scan_person_worth(payload: ModelScorePayload) -> None:
    narratives = [payload.reasoning, payload.tailoring]
    narratives.extend(item.note for item in payload.criteria)
    narratives.extend(item.name for item in payload.criteria)
    narratives.extend(payload.missing_requirements)
    for text in narratives:
        if _PERSON_WORTH_PATTERN.search(text):
            raise MalformedScoreOutput(
                "model output judges a person's worth instead of job fit"
            )


def _ground_evidence(
    payload: ModelScorePayload, *, posting: str, profile: str
) -> list[Evidence]:
    sources = {"posting": posting, "profile": profile}
    grounded: list[Evidence] = []
    for item in payload.evidence:
        quote = item.quote.strip()
        if not quote or quote not in sources[item.source]:
            raise MalformedScoreOutput(
                "model evidence quote is not grounded in the named source"
            )
        grounded.append(Evidence(source=item.source, quote=quote))
    return grounded


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def _has_complete_json_value(segment: str) -> bool:
    """True when ``segment`` already parses as one complete JSON value."""

    try:
        json.JSONDecoder(parse_constant=_reject_constant).raw_decode(segment)
    except (ValueError, TypeError):
        return False
    return True


def _extract_json_object(text: str) -> str:
    """Return the single JSON object in ``text``, unwrapping one fence/prose shell.

    At most one fence is unwrapped. A prefix or suffix may be harmless prose,
    but any prefix containing JSON structural characters (``[``, ``]``, ``,``)
    or that already parses as a complete JSON value -- or a suffix carrying a
    second object -- is rejected, so two answers or array junk are never
    silently stripped.
    """

    candidates: list[str] = [text]
    fences = list(_FENCE_RE.finditer(text))
    if len(fences) == 1:
        candidates = [fences[0].group(1)]
        outside = (text[: fences[0].start()] + text[fences[0].end() :]).strip()
        if outside:
            if _has_complete_json_value(outside):
                raise MalformedScoreOutput("model output must be exactly one JSON object")
            if "{" in outside and "}" in outside:
                start = outside.find("{")
                end = outside.rfind("}")
                if start >= 0 and end > start:
                    try:
                        json.loads(outside[start : end + 1], parse_constant=_reject_constant)
                    except (ValueError, TypeError):
                        pass
                    else:
                        raise MalformedScoreOutput(
                            "model output must be exactly one JSON object"
                        )
    for candidate in candidates:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start < 0 or end < start:
            continue
        prefix = candidate[:start].strip()
        if prefix and (
            any(mark in prefix for mark in "[],") or _has_complete_json_value(prefix)
        ):
            raise MalformedScoreOutput("model output must be exactly one JSON object")
        snippet = candidate[start : end + 1]
        try:
            raw = json.loads(snippet, parse_constant=_reject_constant)
        except (ValueError, TypeError):
            continue
        if not isinstance(raw, dict):
            continue
        # A second JSON value after the first object means two answers.
        trailing = candidate[end + 1 :].strip()
        if trailing:
            if _has_complete_json_value(trailing):
                raise MalformedScoreOutput("model output must be exactly one JSON object")
            if any(mark in trailing for mark in "[{"):
                try:
                    json.loads(trailing, parse_constant=_reject_constant)
                except (ValueError, TypeError):
                    pass
                else:
                    raise MalformedScoreOutput("model output must be exactly one JSON object")
        return snippet
    raise MalformedScoreOutput("model output is not exactly one JSON object")


def parse_model_output(
    content: str, *, posting_text: str, profile_text: str
) -> ParsedScore:
    """Parse exactly one grounded JSON object, unwrapping one fence/prose shell."""

    if not isinstance(content, str):
        raise MalformedScoreOutput("model output is not text")
    text = content.strip()
    if not text:
        raise MalformedScoreOutput("model output is empty")
    snippet = _extract_json_object(text)
    try:
        raw = json.loads(snippet, parse_constant=_reject_constant)
    except (ValueError, TypeError):
        raise MalformedScoreOutput("model output is not valid JSON") from None
    if not isinstance(raw, dict):
        raise MalformedScoreOutput("model output must be a JSON object")
    try:
        payload = ModelScorePayload.model_validate(raw)
    except ValueError:
        raise MalformedScoreOutput("model output does not match the score schema") from None

    _scan_person_worth(payload)
    evidence = _ground_evidence(payload, posting=posting_text, profile=profile_text)

    dimensions: dict[str, float] = {
        name: _number(payload.dimensions[name]) for name in DIMENSION_NAMES
    }
    return ParsedScore(
        dimensions=dimensions,
        model_fit=compute_model_fit(dimensions),
        criteria=payload.criteria,
        evidence=evidence,
        missing_requirements=payload.missing_requirements,
        reasoning=payload.reasoning,
        tailoring=payload.tailoring,
    )


__all__ = [
    "DIMENSION_NAMES",
    "DIMENSION_WEIGHTS",
    "FRESHNESS_WINDOW_DAYS",
    "MAX_CRITERIA",
    "MAX_EVIDENCE",
    "MAX_MISSING",
    "MAX_QUOTE_LENGTH",
    "MODEL_FIT_WEIGHT",
    "FRESHNESS_WEIGHT",
    "Criterion",
    "Evidence",
    "MalformedScoreOutput",
    "MissingScoreModel",
    "MissingScoreProfile",
    "ModelScorePayload",
    "ParsedScore",
    "ScoreResult",
    "ScoringError",
    "UnknownScoreJob",
    "build_score_request",
    "compute_freshness",
    "compute_model_fit",
    "compute_score",
    "parse_model_output",
    "posting_text",
    "profile_text",
]
