"""Profiles never carry psychological or health traits.

The ``PsychTraits`` section and ``personality.stress_tolerance`` are gone
from the schema. Older profiles that still contain them are cleaned when
loaded, so the fields are neither stored back nor sent to an LLM; the
only plain fact in the old section (spoken languages) moves to the
top-level ``languages`` field.
"""

from __future__ import annotations

from pathlib import Path

from core.config import CandidateProfile as RuntimeProfile
from core.profile.schema import CandidateProfile, Personality

_LEGACY = {
    "psych_traits": {
        "adhd": True,
        "stress_sensitivity": True,
        "overwhelmed_by": ["open-plan offices"],
        "triggers": ["live coding"],
        "languages": [{"name": "English", "level": "Fluent"}],
    },
    "personality": {"stress_tolerance": "low", "prefers_async_thinking": True},
}
_FORBIDDEN = (
    "psych_traits",
    "adhd",
    "stress_sensitivity",
    "stress_tolerance",
    "overwhelmed_by",
    "triggers",
)


def test_schema_has_no_health_trait_fields() -> None:
    assert "psych_traits" not in CandidateProfile.model_fields
    assert "stress_tolerance" not in Personality.model_fields
    assert "languages" in CandidateProfile.model_fields


def test_legacy_traits_are_dropped_on_load() -> None:
    dumped = CandidateProfile.model_validate(_LEGACY).model_dump_json()
    for name in _FORBIDDEN:
        assert name not in dumped, name
    profile = CandidateProfile.model_validate(_LEGACY)
    assert [lang.name for lang in profile.languages] == ["English"]
    assert profile.personality.prefers_async_thinking is True


def test_runtime_profile_sent_to_llm_has_no_traits() -> None:
    """The scorer serialises ``core.config.CandidateProfile`` into the prompt."""
    dumped = RuntimeProfile(**_LEGACY).model_dump_json()
    for name in _FORBIDDEN:
        assert name not in dumped, name


def test_extraction_prompt_does_not_ask_for_traits() -> None:
    prompt = (
        Path(__file__).resolve().parents[2] / "prompts" / "extract_profile.md"
    ).read_text(encoding="utf-8")
    for name in _FORBIDDEN:
        assert name not in prompt, name
