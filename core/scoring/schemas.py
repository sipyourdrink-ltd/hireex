"""Pure-pydantic I/O schemas for the scoring pipeline.

This module is intentionally decoupled from SQLModel/DB row models so the
prompt parser can validate LLM output without dragging in SQL defaults or
table metadata. The DB-row model (`core.db.models.JobScore`) persists the
same fields but is a separate concern.

MT-125 — every axis used to be a strict ``ge=0, le=10`` (or ``ge=1, le=99``)
``Field``; an LLM that emitted ``role_fit: 11.5`` raised ``ValidationError``,
the ``_RETRYABLE`` set in :mod:`core.llm.backends.openrouter` retried the
same prompt against the same model (same probability of misbehaving), and
the row burnt 2x cost for a deterministic outcome. Replaced the bounds with
``field_validator`` clamps that pin values into range, log a structured
WARN, and let the request succeed on the first call. The ``ValidationError``
side of the retry path is removed in :mod:`core.llm.backends.openrouter`.

MT-311 / MT-317 / MT-318 — score-drawer non-nerd lens. The scorer also
emits ``reasoning_summary`` (one-sentence agent voice), ``match_evidence``
(structured CV ↔ JD pairs), and ``dealbreaker_reason`` (which platform-
side filter rejected the row, if any). All three are optional with safe
defaults so an old-prompt LLM response still parses; the drawer hides
each block when the field is missing.
"""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel, Field, field_validator

log = logging.getLogger(__name__)


_DEALBREAKER_VALUES: tuple[str, ...] = (
    "visa",
    "location",
    "comp_floor",
    "il_only",
    "other",
)
DealbreakerReason = Literal[
    "visa",
    "location",
    "comp_floor",
    "il_only",
    "other",
]


class MatchEvidence(BaseModel):
    """MT-318 — structured CV ↔ JD evidence the drawer renders.

    Each list captures a slice of the overlap:

    * ``matched``: skills present on both résumé and JD (positive signal).
    * ``missing``: JD asks for these but the résumé does not list them.
    * ``bonus``:   résumé lists these on top of the JD's stated stack.

    All three are optional and default to empty so a partial scorer
    response still parses. The persistence layer caps each list before
    JSONB write to keep the row width bounded.
    """

    matched: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    bonus: list[str] = Field(default_factory=list)

    @field_validator("matched", "missing", "bonus", mode="before")
    @classmethod
    def _normalise(cls, v: object) -> list[str]:
        """Coerce ``None`` / non-iterable inputs into a clean list of strings."""
        if v is None:
            return []
        if isinstance(v, str):
            stripped = v.strip()
            return [stripped] if stripped else []
        try:
            return [str(item).strip() for item in v if str(item).strip()]
        except TypeError:
            return []


def _clamp_int(value: float, *, axis: str, lo: int, hi: int) -> int:
    """Pin ``value`` into ``[lo, hi]`` and emit a WARN on out-of-range input."""
    raw = float(value)
    clamped = max(float(lo), min(float(hi), raw))
    if clamped != raw:
        log.warning(
            "score.axis_clamped axis=%s raw=%r clamped=%r",
            axis,
            raw,
            clamped,
        )
    return round(clamped)


def _clamp_float(value: float, *, axis: str, lo: float, hi: float) -> float:
    """Pin ``value`` into ``[lo, hi]`` and emit a WARN on out-of-range input."""
    raw = float(value)
    clamped = max(lo, min(hi, raw))
    if clamped != raw:
        log.warning(
            "score.axis_clamped axis=%s raw=%r clamped=%r",
            axis,
            raw,
            clamped,
        )
    return clamped


class JobScore(BaseModel):
    """LLM scoring output for a single job listing.

    Integer axes on a 1-99 scale mirror the legacy match/penalty/risk/
    friction cluster; 0-10 axes follow the rubric in
    ``prompts/score_job.md``. Both ``reasoning`` and ``tailoring_hint``
    are surfaced verbatim in the UI.

    MT-125: every numeric axis is clamped via ``field_validator`` rather
    than rejected with ``ValidationError``. An LLM emitting ``role_fit:
    11.5`` produces ``role_fit=10.0`` plus a structured WARN log line —
    the row always parses, the retry path never burns paid cost on a
    deterministic schema mismatch, and the operator can still observe
    misbehaviour count via the proc metrics dashboard.

    MT-311 / MT-317 / MT-318 add three optional fields the drawer
    consumes; legacy LLM responses without them parse fine.
    """

    match_score: int
    penalty_score: int
    risk_score: int
    friction_score: int

    # v2 axes (0.0-10.0 floats, 1 decimal): see prompts/score_job.md
    # [OUTPUT] for the decimal contract.
    role_fit: float
    stack_match: float
    ai_depth: float
    salary_potential: float
    growth: float

    reasoning: str
    tailoring_hint: str = ""

    # MT-311 — one-sentence summary keyed to the strongest match signal.
    # Optional; legacy prompts parse fine and the drawer falls back to
    # the first sentence of ``reasoning``.
    reasoning_summary: str | None = Field(default=None)

    # MT-318 — structured CV ↔ JD evidence pairs. Defaulting to ``None``
    # (rather than an empty MatchEvidence) preserves the "not extracted"
    # vs "extracted but empty" distinction so the drawer can render
    # "we couldn't extract specific skills" gracefully.
    match_evidence: MatchEvidence | None = Field(default=None)

    # MT-317 — when the platform pre-filtered the row (visa, location,
    # comp floor, IL-only) the scorer tags the reason so the drawer
    # can render the polite "Filtered for you, not by you." empty-state.
    dealbreaker_reason: DealbreakerReason | None = Field(default=None)

    @field_validator("dealbreaker_reason", mode="before")
    @classmethod
    def _normalise_dealbreaker(cls, v: object) -> str | None:
        """Trim + lower-case + map unknown values to ``other``.

        Accepts free-text the LLM might emit (``"VISA"``, ``" Other "``,
        ``"compensation"``) and coerces into the closed enum so the
        persisted row is always safe to render.
        """
        if v is None or v == "":
            return None
        s = str(v).strip().lower().replace("-", "_").replace(" ", "_")
        if not s:
            return None
        if s in _DEALBREAKER_VALUES:
            return s
        log.warning("score.dealbreaker_unknown raw=%r mapped=other", v)
        return "other"

    @field_validator(
        "match_score",
        "penalty_score",
        "risk_score",
        "friction_score",
        mode="before",
    )
    @classmethod
    def _clamp_int_axis(cls, v: object, info: object) -> int:
        """Clamp the four integer axes into ``[1, 99]``."""
        try:
            value = float(v)  # accept ints, floats, numeric strings
        except (TypeError, ValueError) as exc:
            raise ValueError(f"non-numeric integer axis: {v!r}") from exc
        return _clamp_int(
            value,
            axis=getattr(info, "field_name", "?"),
            lo=1,
            hi=99,
        )

    @field_validator(
        "role_fit",
        "stack_match",
        "ai_depth",
        "salary_potential",
        "growth",
        mode="before",
    )
    @classmethod
    def _clamp_float_axis(cls, v: object, info: object) -> float:
        """Clamp the five 0-10 float axes into range."""
        try:
            value = float(v)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"non-numeric float axis: {v!r}") from exc
        return _clamp_float(
            value,
            axis=getattr(info, "field_name", "?"),
            lo=0.0,
            hi=10.0,
        )
