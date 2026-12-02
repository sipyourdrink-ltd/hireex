"""Typed candidate-profile schema + IO helpers.

This package exposes a strict Pydantic v2 model (:class:`CandidateProfile`)
that mirrors ``config/candidate_profile.toml`` and sync IO helpers
(``load_profile``, ``dumps``, ``loads``) used by the visual profile editor.
"""

from __future__ import annotations

from core.profile.io import DEFAULT_PROFILE_PATH, dumps, load_profile, loads
from core.profile.schema import (
    CandidateProfile,
    CandidateProfileSection,
    Constraints,
    DomainFocus,
    EducationCerts,
    ExperienceHistory,
    Filters,
    HardNo,
    Management,
    Personality,
    Preferences,
    ProofStackEntry,
    PsychTraits,
    SalaryBands,
    SkillBucket,
    TransferableSkills,
    Weights,
)

__all__ = [
    "DEFAULT_PROFILE_PATH",
    "CandidateProfile",
    "CandidateProfileSection",
    "Constraints",
    "DomainFocus",
    "EducationCerts",
    "ExperienceHistory",
    "Filters",
    "HardNo",
    "Management",
    "Personality",
    "Preferences",
    "ProofStackEntry",
    "PsychTraits",
    "SalaryBands",
    "SkillBucket",
    "TransferableSkills",
    "Weights",
    "dumps",
    "load_profile",
    "loads",
]
