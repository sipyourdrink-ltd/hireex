"""Extraction cascade (§5).

Path A (ATS provider APIs) -> B (schema.org JSON-LD / Microdata) ->
C (HTML heuristic) -> D (LLM custom-HTML probe). Cheapest path first;
stop on the first one that yields a :class:`JobPostingDTO`. Scaffold
exports :class:`ExtractionCascade` and :func:`detect_ats` so downstream
tickets can import stable names.
"""

from __future__ import annotations

from core.agents.extraction.cascade import ExtractionCascade
from core.agents.extraction.fingerprint import ATSFingerprint, detect_ats

__all__ = ("ATSFingerprint", "ExtractionCascade", "detect_ats")
