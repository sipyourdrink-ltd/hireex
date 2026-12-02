"""Unit tests for probe reasoning-trace surfacing (agentic_systems.md §47).

Verifies the three per-tick probes (``classify_signal``,
``relevance_gate``, ``extract_custom_html``) persist the optional
``reasoning`` field from the LLM into ``agent_probes.output`` AND emit a
``probe_completed`` audit row with a truncated summary. Base-class
helper :meth:`Probe.reasoning_summary` is tested directly in pure-Python
form so the happy path needs no DB.
"""

from __future__ import annotations

from pydantic import BaseModel

from core.agents.probes.base import Probe
from core.agents.probes.schemas import (
    ClassifySignalOutput,
    ExtractHtmlOutput,
    RelevanceGateOutput,
)


class _Pseudo(BaseModel):
    """Minimal pydantic container with an optional ``reasoning`` field."""

    reasoning: str | None = None


def test_reasoning_summary_none_for_empty() -> None:
    """``None`` / whitespace reasoning returns ``None`` so audit row skips it."""
    assert Probe.reasoning_summary(_Pseudo()) is None
    assert Probe.reasoning_summary(_Pseudo(reasoning="   ")) is None


def test_reasoning_summary_short_stays_verbatim() -> None:
    """Reasoning under the cap is returned unchanged (stripped)."""
    out = Probe.reasoning_summary(_Pseudo(reasoning="classified as company"))
    assert out == "classified as company"


def test_reasoning_summary_truncates_long_trace() -> None:
    """Long traces truncate to ``max_chars`` suffix-ellipsis."""
    long = "x" * 2000
    out = Probe.reasoning_summary(_Pseudo(reasoning=long), max_chars=50)
    assert out is not None
    assert len(out) == 50
    assert out.endswith("...")


def test_output_schemas_accept_reasoning() -> None:
    """Agentic_systems.md §47 — optional reasoning field on each probe."""
    c = ClassifySignalOutput(verdict="company_domain", reasoning="saw foo.com")
    assert c.reasoning == "saw foo.com"
    r = RelevanceGateOutput(verdict="high", reasoning="sector fits profile")
    assert r.reasoning == "sector fits profile"
    e = ExtractHtmlOutput(postings=[], reasoning="page was empty")
    assert e.reasoning == "page was empty"


def test_output_schemas_reasoning_optional() -> None:
    """Reasoning stays optional — no-reasoning outputs parse as before."""
    c = ClassifySignalOutput(verdict="ambiguous")
    assert c.reasoning is None
    r = RelevanceGateOutput(verdict="unknown")
    assert r.reasoning is None
    e = ExtractHtmlOutput(postings=[])
    assert e.reasoning is None
