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
from domain.scoring_context import MATCH_GUIDANCE, VerifiedTerm, assess_terms, scoring_evidence_text
from domain.scoring_v2 import (
    FORMULA_VERSION_V2,
    V2Assessment,
    V2Computation,
    compute_v2_score,
)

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
    met: bool | None
    kind: Literal["requirement", "preference"] | None = None
    note: str = Field(default="", max_length=MAX_QUOTE_LENGTH)


class ModelScorePayload(BaseModel):
    """The exact JSON object the model must return.

    ``assessment`` is optional: older payloads omit it and stay on formula
    version 1. When present it must be a complete v2 assessment (every numeric
    field required, strict finite values, no defaults) and selects formula
    version 2.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    dimensions: dict[DimensionName, float]
    assessment: V2Assessment | None = None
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
    formula_version: int = 1
    assessment: V2Assessment | None = None
    v2_computation: V2Computation | None = None


class ScoreResult(BaseModel):
    """The persisted scoring result returned to the caller.

    ``formula_version`` 1 is legacy: assessment/multipliers/tier stay empty
    (``{}``/``None``) and are never reinterpreted from a v1 row. Version 2
    carries the full nine-field ``assessment``, both multipliers, ``tier`` and
    ``recommendation``; ``score`` is then the v2 final and ``raw_score`` /
    ``model_fit`` the positive base.
    """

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
    formula_version: int = 1
    assessment: dict[str, float] = Field(default_factory=dict)
    haircut_multiplier: float | None = None
    age_multiplier: float | None = None
    tier: str | None = None
    recommendation: str | None = None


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


def scoring_posting_text(posting: Any) -> str:
    """The same posting evidence is used by the model, quote verifier and cache."""

    return scoring_evidence_text(posting_text(posting), posting)


# A year, optionally with its month and day on either side.
_DATE = r"(?:(?:\d{1,2}[./-]){0,2}(?:19|20)\d\d(?:[./-]\d{1,2}){0,2})"
_CONTACT_PATTERN = re.compile(
    # Matched first and put back: employment dates have as many digits as a
    # phone number and the ranking needs them.
    rf"(?P<dates>(?<![\w+./-])\(?{_DATE}(?:\s*[-\u2013\u2014]\s*|\s+){_DATE}(?!\w|[./-]\d))|"
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"  # email
    r"|(?:https?://|www\.)[^\s,;)]*[^\s,;).]"  # web address
    r"|\b(?:[\w-]+\.)+[a-z]{2,}/[^\s,;)]*[^\s,;).]"  # domain with a path
    r"|\+\d(?:[ ().-]*\d){6,}"  # international phone number
    r"|(?<![\w.,])\(?\d(?:[ ().-]{0,2}\d){8,}(?!\w)",  # national phone number
    re.IGNORECASE,
)


def _name_pattern(full_name: str | None) -> re.Pattern[str] | None:
    """The whole name in any case, and each of its parts as the user wrote it."""

    if not full_name or not full_name.strip():
        return None
    parts = [f"(?i:{re.escape(full_name.strip())})"]
    parts.extend(re.escape(word) for word in full_name.split() if len(word) >= 3)
    return re.compile(rf"(?<!\w)(?:{'|'.join(parts)})(?!\w)")


def profile_text(profile: CandidateProfile) -> str:
    """The profile as a model may see it: no name and no contact detail.

    Ranking needs neither. Free text is cleaned too, because a headline or
    summary often repeats both. A street address written in prose is not
    detected.
    """

    name = _name_pattern(profile.full_name)

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            value = _CONTACT_PATTERN.sub(
                lambda found: found["dates"] or "[removed]", value
            )
            return name.sub("[removed]", value) if name is not None else value
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    document = profile.model_dump(mode="json", exclude={"full_name"})
    return json.dumps(
        {key: clean(value) for key, value in document.items()},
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
  "assessment": {"match_score": 0-100, "penalty": 0-100, "risk": 0-100,
    "friction": 0-100, "role_fit": 0-10, "stack_match": 0-10,
    "ai_depth": 0-10, "salary_potential": 0-10, "growth": 0-10},
  "criteria": [{"name": "...", "kind": "requirement" | "preference",
                "met": true | false | null, "note": "..."}],
  "evidence": [{"source": "posting" | "profile", "quote": "exact substring"}],
  "missing_requirements": ["..."],
  "reasoning": "...",
  "tailoring": "concrete application guidance"
}

The assessment object is required on every answer and must contain exactly the
nine fields above: "match_score", "penalty", "risk", "friction" are numbers
from 0-100 (0 is none) and "role_fit", "stack_match", "ai_depth",
"salary_potential", "growth" are numbers from 0-10. Do not omit any field and
do not add any other field. Do not provide any defaults inside the assessment:
every value must be your own judgement grounded in the posting and the profile;
an absent or invented value is rejected and the whole answer is discarded.
The final score is computed deterministically from these numbers, so score
only what the evidence supports: "match_score" is the overall requirement
match, "penalty" the severity of missing hard requirements, "risk" the
uncertainty or mismatch risk, "friction" the application or process friction,
and the five 0-10 axes the role fit, stack match, AI depth, salary potential
and growth respectively. All nine are required; none may be omitted.

Every evidence quote MUST be copied verbatim from the named source. Do not invent
quotes and do not paraphrase them inside the quote field.
"""


def build_score_request(
    profile: CandidateProfile,
    posting: Any,
    *,
    model: str | None = None,
    reasoning: ReasoningEffort = "low",
    num_ctx: int = 4096,
) -> ModelRequest:
    """One deterministic request carrying only the profile, posting, and model.

    ``reasoning`` defaults to ``low`` for backward compatibility; callers with a
    stored preference (``app.services.scoring.score_posting``) pass
    ``settings.reasoning`` and ``settings.num_ctx`` explicitly so the saved
    choices are honoured by the actual provider request.
    """

    terms = [term.model_dump(mode="json") for term in assess_terms(profile, posting)]
    user_content = (
        "PROFILE_JSON:\n"
        f"{profile_text(profile)}\n\n"
        "POSTING:\n"
        f"{scoring_posting_text(posting)}\n\n"
        f"VERIFIED_CRITERIA:\n{json.dumps(terms, ensure_ascii=False)}"
    )
    return ModelRequest(
        messages=[
            ModelMessage(role="system", content=SYSTEM_PROMPT + "\n\n" + MATCH_GUIDANCE),
            ModelMessage(role="user", content=user_content),
        ],
        model=model,
        temperature=0.0,
        max_output_tokens=4096,
        reasoning=reasoning,
        num_ctx=num_ctx,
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
    content: str,
    *,
    posting_text: str,
    profile_text: str,
    age_days: float = 0.0,
    verified_terms: tuple[VerifiedTerm, ...] = (),
) -> ParsedScore:
    """Parse exactly one grounded JSON object, unwrapping one fence/prose shell.

    Payloads carrying an ``assessment`` run the v2 computation at ``age_days``
    and report formula version 2; the parsed ``model_fit`` then stays the v2
    positive base (the audit ``raw_score``), while the final score lives on
    ``v2_computation.final_score``. Payloads without one stay on formula
    version 1 and keep the original weighted-axes ``model_fit``.
    """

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
    criteria = [Criterion.model_validate(term.model_dump()) for term in verified_terms]
    verified_names = {term.name.casefold() for term in verified_terms}
    criteria.extend(
        item for item in payload.criteria if item.name.strip().casefold() not in verified_names
    )
    missing = [
        term.name for term in verified_terms if term.kind == "requirement" and term.met is False
    ]
    missing.extend(
        name
        for name in payload.missing_requirements
        if name.strip().casefold() not in verified_names
    )
    evidence = _ground_evidence(payload, posting=posting_text, profile=profile_text)

    dimensions: dict[str, float] = {
        name: _number(payload.dimensions[name]) for name in DIMENSION_NAMES
    }
    if payload.assessment is not None:
        try:
            computation = compute_v2_score(payload.assessment, age_days=age_days)
        except ValueError:
            raise MalformedScoreOutput(
                "model output does not match the score schema"
            ) from None
        return ParsedScore(
            dimensions=dimensions,
            model_fit=computation.positive_base,
            criteria=criteria,
            evidence=evidence,
            missing_requirements=missing,
            reasoning=payload.reasoning,
            tailoring=payload.tailoring,
            formula_version=FORMULA_VERSION_V2,
            assessment=payload.assessment,
            v2_computation=computation,
        )
    return ParsedScore(
        dimensions=dimensions,
        model_fit=compute_model_fit(dimensions),
        criteria=criteria,
        evidence=evidence,
        missing_requirements=missing,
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
    "FORMULA_VERSION_V2",
    "MalformedScoreOutput",
    "MissingScoreModel",
    "MissingScoreProfile",
    "ModelScorePayload",
    "ParsedScore",
    "V2Assessment",
    "V2Computation",
    "ScoreResult",
    "ScoringError",
    "UnknownScoreJob",
    "build_score_request",
    "compute_freshness",
    "compute_model_fit",
    "compute_score",
    "compute_v2_score",
    "parse_model_output",
    "posting_text",
    "profile_text",
]
