"""Pydantic v2 input/output models for the three A-08 LLM probes.

Six models — one input + one output for each of ``extract_custom_html``,
``classify_signal``, ``relevance_gate``. All outputs use
``extra="forbid"`` so stray keys from a creative LLM response fail
pydantic validation and trigger the N-tier fallback chain rather than
silently leaking garbage into the graph.

Bounded to the ticket §7 contract: input size caps live on the input
models; verdict enums live on the output models; nothing here emits
tokens.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# --------------------------------------------------------------------------- #
# extract_custom_html (§7.1 — Path D of the extraction cascade).
# --------------------------------------------------------------------------- #


class ExtractHtmlInput(BaseModel):
    """Inputs for the ``extract_custom_html`` probe.

    ``html`` is normalized and truncated to 30k chars inside the probe
    before the cache key is computed; callers pass the raw page body.
    """

    model_config = ConfigDict(extra="forbid")

    html: str = Field(min_length=1)
    company_name: str = Field(min_length=1, max_length=300)
    company_domain: str = Field(min_length=1, max_length=255)
    careers_url: str = Field(min_length=1, max_length=2000)


class ExtractedPosting(BaseModel):
    """One job-posting row extracted from raw HTML.

    Mirrors the subset of :class:`JobPostingDTO` that Path D can realistically
    recover from an unstructured careers page.
    """

    model_config = ConfigDict(extra="forbid")

    role_title: str = Field(min_length=1, max_length=500)
    location: str | None = Field(default=None, max_length=300)
    work_type: Literal["remote", "hybrid", "onsite", "unknown"] = "unknown"
    description: str | None = Field(default=None, max_length=10_000)
    apply_url: str = Field(min_length=1, max_length=2000)


class ExtractHtmlOutput(BaseModel):
    """Probe output: up to 50 postings or an empty list (default-on-error).

    ``reasoning`` is an optional free-text trace per agentic_systems.md §47
    (Anthropic 2025: "Reasoning Models Don't Always Say What They Think" —
    CoTs become less faithful on harder tasks, so we record what the model
    *says* it did, labelled as such, never treated as ground truth). Cap at
    2000 chars so a runaway trace cannot balloon the ``agent_probes`` row;
    the field is excluded from the cache-key hash so equal structured
    outputs still dedupe across different reasoning phrasings.
    """

    model_config = ConfigDict(extra="forbid")

    postings: list[ExtractedPosting] = Field(default_factory=list, max_length=50)
    reasoning: str | None = Field(default=None, max_length=2000)


# --------------------------------------------------------------------------- #
# classify_signal (§7.2 — signal-to-company fallback when deterministic
# resolution exhausts).
# --------------------------------------------------------------------------- #


class ClassifySignalInput(BaseModel):
    """Inputs for the ``classify_signal`` probe.

    ``raw_text`` is capped at 4000 chars; callers truncate *before* hashing
    so the cache key stays stable across different upstream truncations.
    """

    model_config = ConfigDict(extra="forbid")

    raw_text: str = Field(min_length=1, max_length=4000)
    channel_hint: str = Field(min_length=1, max_length=64)


class ClassifySignalOutput(BaseModel):
    """Probe output: one of three verdicts, optional domain + reason.

    Default-on-error (blueprint §14.2): ``verdict="ambiguous"``. The
    coordinator treats ``ambiguous`` as a no-op so a probe outage never
    mints a spurious company row.

    ``reasoning`` is the model's self-reported deliberation (agentic_
    systems.md §47 caveat applies — stored for operator replay, never
    trusted as ground truth). Capped to 2000 chars.
    """

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["company_domain", "ambiguous", "not_hiring_signal"]
    domain: str | None = Field(default=None, max_length=255)
    reason: str | None = Field(default=None, max_length=300)
    reasoning: str | None = Field(default=None, max_length=2000)


# --------------------------------------------------------------------------- #
# relevance_gate (§7.3 — optional tiebreaker when a new Company enters
# via signal expansion under budget pressure).
# --------------------------------------------------------------------------- #


class RelevanceGateInput(BaseModel):
    """Inputs for the ``relevance_gate`` probe.

    ``blurb`` is the short public description (≤1000 chars); the probe
    never sees the full site HTML — that is Path D's job, not the gate's.
    """

    model_config = ConfigDict(extra="forbid")

    company_name: str = Field(min_length=1, max_length=300)
    company_domain: str = Field(min_length=1, max_length=255)
    blurb: str = Field(default="", max_length=1000)
    target_sectors: list[str] = Field(default_factory=list)
    core_stack: list[str] = Field(default_factory=list)


class RelevanceGateOutput(BaseModel):
    """Probe output: four-way verdict + optional reason.

    Default-on-error (blueprint §14.2): ``verdict="unknown"`` — never
    ``"high"``. Silent high-verdict defaults poison the coordinator by
    promoting dormant companies solely on a transient probe outage.

    ``reasoning`` is the model's self-reported deliberation, stored for
    operator replay per agentic_systems.md §47 with the explicit caveat
    that reasoning traces are not always faithful on harder tasks.
    Capped to 2000 chars so a runaway trace cannot balloon the probe row.
    """

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["high", "medium", "low", "unknown"]
    reason: str | None = Field(default=None, max_length=300)
    reasoning: str | None = Field(default=None, max_length=2000)


__all__ = (
    "ClassifySignalInput",
    "ClassifySignalOutput",
    "ExtractHtmlInput",
    "ExtractHtmlOutput",
    "ExtractedPosting",
    "RelevanceGateInput",
    "RelevanceGateOutput",
)
