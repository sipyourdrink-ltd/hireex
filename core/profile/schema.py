"""Typed candidate-profile schema (Pydantic v2).

The model mirrors ``config/candidate_profile.toml``. Every field carries a
default so an empty TOML still parses, and docstrings are written so a
UI code-generator can derive human-readable labels and help text directly
from the schema.

Sections are intentionally permissive (``extra="allow"``) where the TOML
carries free-form keys the scoring prompt ingests opaquely
(``preferences.positive_modifiers``, ``transferable_skills.mappings`` …)
while still typing the well-known keys the visual editor needs.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Base(BaseModel):
    """Base model: permissive extras, populate-by-name, validate-assignment."""

    model_config = ConfigDict(
        extra="allow",
        populate_by_name=True,
        validate_assignment=True,
    )


class ProofStackEntry(_Base):
    """One portfolio project the scoring prompt may cite by name."""

    name: str = Field(default="", description="Project name")
    type: str = Field(
        default="", description="Project type, e.g. 'multi-agent orchestrator'"
    )
    tagline: str = Field(default="", description="One-line description")
    signals: list[str] = Field(
        default_factory=list,
        description="Short, quantified capability / distribution signals",
    )


class CandidateProfileSection(_Base):
    """Top-line positioning (``[candidateProfile]``)."""

    identity: str = Field(
        default="",
        description="One-line positioning: role archetype, seniority, geography",
    )
    summary: str = Field(
        default="",
        description="3-4 sentence narrative summary consumed by the scoring prompt",
    )
    total_years: int = Field(
        default=0, description="Total years of professional experience"
    )
    target_roles: list[str] = Field(
        default_factory=list,
        description="Primary and secondary target job titles",
    )
    proof_stack: list[ProofStackEntry] = Field(
        default_factory=list,
        description="Up to 3 portfolio projects the scoring prompt can cite by name",
    )


class SkillBucket(_Base):
    """A tier bucket (core / secondary / exploratory)."""

    tools: list[str] = Field(
        default_factory=list,
        description="Tools / frameworks / stacks in this tier",
    )


class TransferableSkills(_Base):
    """Skills you can ramp into quickly (``[transferable_skills]``)."""

    tools: list[str] = Field(
        default_factory=list,
        description="Tools treated as ramp-up rather than missing-skill penalty",
    )
    max_ramp_weeks: int = Field(
        default=4,
        description="Upper bound on ramp time before the skill is counted as gap",
    )
    mappings: dict[str, str] = Field(
        default_factory=dict,
        description="Short note per tool explaining why it is ramp, not blocker",
    )


class Management(_Base):
    """Management / leadership preferences (``[management]``)."""

    people_lead: bool = Field(default=False, description="Willing to be a people lead")
    max_team_size: int = Field(default=10, description="Maximum team size to lead")
    want_architect_role: bool = Field(
        default=False,
        description="Open to Staff / Principal architect tracks",
    )
    technical_lead: bool = Field(default=False, description="Open to tech-lead roles")
    mentoring: bool = Field(
        default=True, description="Open to mentoring responsibilities"
    )


class HardNo(_Base):
    """Absolute dealbreakers (``[hard_no]``).

    Each key is a named condition; the value is ``True`` when the
    condition is an active dealbreaker. Extra keys are allowed so new
    dealbreakers can be added without a model change.
    """

    on_call_24x7: bool = Field(
        default=False, description="24/7 on-call rotation is a hard no"
    )
    ic2_software_engineer_ii: bool = Field(
        default=False,
        description="IC2 / Software Engineer II seniority is a hard no",
    )
    yc_seed_sole_ai_engineer: bool = Field(
        default=False,
        description="Sole AI engineer at a YC-seed / pre-Series-A is a hard no",
    )
    defense_classified: bool = Field(
        default=False,
        description="Defense / military / classified work is a hard no",
    )
    clinical_trials_pharma_no_ai_framing: bool = Field(
        default=False,
        description="Clinical trials / pharma without AI framing is a hard no",
    )
    onsite_tel_aviv_no_remote: bool = Field(
        default=False,
        description="On-site Tel Aviv without remote option is a hard no",
    )
    primary_language_go: bool = Field(
        default=False,
        description="Role where Go is the primary language is a hard no",
    )
    primary_language_cpp: bool = Field(
        default=False,
        description="Role where C++ is the primary language is a hard no",
    )
    security_clearance: bool = Field(
        default=False,
        description="Roles requiring security clearance are a hard no",
    )
    rf_hardware: bool = Field(
        default=False,
        description="RF / hardware / firmware roles are a hard no",
    )


class Weights(_Base):
    """Scoring weights (``[weights]``)."""

    penalty_weight: float = Field(
        default=1.0, description="Weight applied to missing-skill penalties"
    )
    risk_weight: float = Field(
        default=1.0, description="Weight applied to risk signals"
    )
    friction_weight: float = Field(
        default=0.9, description="Weight applied to friction signals"
    )


class PositiveModifiers(_Base):
    """Free-form positive-modifier buckets for the scoring prompt."""

    # Well-known buckets surfaced in the UI; extras ride on ``extra="allow"``.
    title_exact_match: list[str] = Field(
        default_factory=list,
        description="Titles that should trigger a score boost",
    )
    frontier_labs: list[str] = Field(
        default_factory=list,
        description="Frontier AI labs that should trigger a score boost",
    )
    legal_ai_wedge: list[str] = Field(
        default_factory=list,
        description="Legal / trustworthy-AI companies that should trigger a boost",
    )
    open_core_dna: list[str] = Field(
        default_factory=list,
        description="Open-core / DevSecOps companies that should trigger a boost",
    )
    company_whitelist: list[str] = Field(
        default_factory=list,
        description="Companies you'd accept at a premium",
    )
    bernstein_thesis_signals: list[str] = Field(
        default_factory=list,
        description="Keyword signals tied to the candidate's thesis",
    )


class Preferences(_Base):
    """Preferred / avoided / favourite domains + work style (``[preferences]``)."""

    preferred_domains: list[str] = Field(
        default_factory=list, description="Domains you target"
    )
    avoid_domains: list[str] = Field(
        default_factory=list, description="Domains you actively avoid"
    )
    favourite_domains: list[str] = Field(
        default_factory=list,
        description="Dream-job domains",
    )
    work_style: str = Field(default="", description="Preferred work style description")
    preferred_work_modes: list[str] = Field(
        default_factory=list,
        description="e.g. 'remote', 'hybrid_with_visa_path'",
    )
    incident_management: bool = Field(
        default=False,
        description="Open to incident-management duties",
    )
    reject_phrases: list[str] = Field(
        default_factory=list,
        description="Phrases that should reject a job outright",
    )
    positive_modifiers: PositiveModifiers = Field(
        default_factory=PositiveModifiers,
        description="Positive-modifier buckets the scoring prompt consumes",
    )


class Personality(_Base):
    """Personality / learning-style signals (``[personality]``)."""

    learning_curve_penalty: str = Field(
        default="low",
        description="How much a steep learning curve should penalise a role ('low'/'medium'/'high')",
    )
    stress_tolerance: str = Field(
        default="low",
        description="Self-assessed stress tolerance ('low'/'medium'/'high')",
    )
    prefers_async_thinking: bool = Field(
        default=True,
        description="Prefers async / written communication over live meetings",
    )
    values_business_impact: bool = Field(
        default=True,
        description="Values business impact over pure tech novelty",
    )
    prefers_product_oriented_teams: bool = Field(
        default=True,
        description="Prefers product-oriented teams over platform-only",
    )
    ai_assisted_developer: bool = Field(
        default=True,
        description="Works as an AI-assisted developer by default",
    )
    prefers_llm_nlp: bool = Field(
        default=True,
        description="Prefers LLM / NLP domains",
    )
    operator_facing: bool = Field(
        default=True,
        description="Operator-facing IC, not research-facing",
    )
    ships_end_to_end: bool = Field(
        default=True,
        description="Ships end-to-end across the full stack",
    )


class ExperienceRole(_Base):
    """One row of the experience history."""

    title: str = Field(default="", description="Role title")
    company: str = Field(default="", description="Company name")
    start_year: int = Field(default=0, description="Start year (YYYY)")
    end_year: int | None = Field(
        default=None, description="End year (YYYY); None if current"
    )
    highlights: list[str] = Field(
        default_factory=list,
        description="Quantified outcomes, not responsibilities",
    )


class ExperienceHistory(_Base):
    """Roles list (``[experience_history]``)."""

    roles: list[ExperienceRole] = Field(
        default_factory=list,
        description="Chronological list of roles",
    )


class Degree(_Base):
    """A single degree entry."""

    degree: str = Field(
        default="", description="Degree title, e.g. 'BSc Applied Math & CS'"
    )
    institution: str = Field(default="", description="Institution name")
    year: int = Field(default=0, description="Graduation year")


class Certification(_Base):
    """A single certification entry."""

    name: str = Field(default="", description="Certification name")
    provider: str = Field(default="", description="Issuing provider / institution")
    year: int = Field(default=0, description="Year obtained")


class EducationCerts(_Base):
    """Education & certifications (``[education_certs]``)."""

    degrees: list[Degree] = Field(default_factory=list, description="Academic degrees")
    certs: list[Certification] = Field(
        default_factory=list,
        description="Professional certifications",
    )


class Language(_Base):
    """A language + proficiency level."""

    name: str = Field(default="", description="Language name")
    level: str = Field(
        default="", description="Proficiency (Native/Fluent/Conversational/Basic)"
    )


class PsychTraits(_Base):
    """Psychological traits / preferences (``[psych_traits]``)."""

    adhd: bool = Field(default=False, description="Self-identified ADHD")
    stress_sensitivity: bool = Field(
        default=False, description="Elevated stress sensitivity"
    )
    dislikes_24x7_oncall: bool = Field(
        default=True,
        description="Strong dislike of 24/7 on-call rotations",
    )
    prefers_llm_assisted_automation: bool = Field(
        default=True,
        description="Prefers LLM-assisted automation",
    )
    ai_assisted_developer: bool = Field(
        default=True,
        description="AI-assisted developer workflow",
    )
    overwhelmed_by: list[str] = Field(
        default_factory=list,
        description="Environments that lead to burnout",
    )
    triggers: list[str] = Field(
        default_factory=list,
        description="Interview / work formats that disqualify a role",
    )
    languages: list[Language] = Field(
        default_factory=list,
        description="Spoken languages + proficiency",
    )
    cultural_values: list[str] = Field(
        default_factory=list,
        description="Cultural values you want reflected in the team",
    )


class Filters(_Base):
    """Title / text filters (``[filters]``)."""

    exclude_roles: list[str] = Field(
        default_factory=list,
        description="Job titles to exclude outright",
    )
    notes: str = Field(
        default="",
        description="Free-form notes the scoring prompt may reference",
    )


class GeographyGate(_Base):
    """Geography gate (``[constraints.geography]``)."""

    preferred: str = Field(default="", description="Top preference, e.g. 'remote-EMEA'")
    primary_regions: list[str] = Field(
        default_factory=list,
        description="Primary regions you'd take without visa friction",
    )
    acceptable_with_visa: list[str] = Field(
        default_factory=list,
        description="Visa paths you'd pursue",
    )
    neutral: str = Field(default="", description="Geographies you're indifferent to")
    penalized: str = Field(
        default="",
        description="Geographies you'd rather avoid but not reject",
    )
    dealbreaker: str = Field(
        default="",
        description="Geographies that disqualify a role",
    )
    israel_policy: str = Field(
        default="",
        description="Israel-specific filter policy (e.g. 'insurance-only, 48K NIS floor')",
    )


class SalaryBands(_Base):
    """Salary floor / target / stretch bands (``[constraints.salary]``).

    Each band is a ``{ currency: amount }`` dict so the UI can render one
    row per currency without knowing the currency set ahead of time.
    """

    floor: dict[str, float] = Field(
        default_factory=dict,
        description="Walk-away floor per currency; below these = skip",
    )
    target_min: dict[str, float] = Field(
        default_factory=dict,
        description="Acceptable-to-target band floor per currency",
    )
    target_max: dict[str, float] = Field(
        default_factory=dict,
        description="Stretch-band top per currency",
    )
    stretch: str = Field(
        default="above target_max",
        description="Free-form note describing the stretch band",
    )


class Constraints(_Base):
    """Hard constraints on work mode, geography, and salary (``[constraints]``)."""

    preferred_work_modes: list[str] = Field(
        default_factory=list,
        description="Preferred work modes (remote / hybrid_with_visa_path / on_site)",
    )
    reject_phrases: list[str] = Field(
        default_factory=list,
        description="Phrases that reject a job outright",
    )
    geography: GeographyGate = Field(
        default_factory=GeographyGate,
        description="Geography gate",
    )
    salary: SalaryBands = Field(
        default_factory=SalaryBands,
        description="Salary floor / target / stretch bands",
    )


class DomainFocus(_Base):
    """Domain focus lists (``[domain_focus]``)."""

    primary: list[str] = Field(
        default_factory=list,
        description="Primary target domains (snake_case slugs)",
    )
    avoid: list[str] = Field(
        default_factory=list,
        description="Domains you reject (snake_case slugs)",
    )


# MT-187: hard cap on the serialised TOML body. 64 KiB is ~10x larger
# than a fully populated profile in practice; anything beyond that is
# adversarial padding (huge headlines, megabyte-long summaries).
_PROFILE_MAX_TOML_BYTES: int = 64 * 1024


class CandidateProfile(_Base):
    """Top-level candidate profile consumed at scoring time.

    Each attribute maps to a TOML section with the same name. Dict-typed
    sections (``skill_levels``, ``avoid_stack``) are free-form because the
    scoring prompt consumes them as bags of key/value pairs.

    MT-187: a top-level ``model_validator`` enforces a 64 KB serialised
    TOML ceiling so a malicious /onboarding/finalize body cannot write
    a 5 MB file to disk.
    """

    @model_validator(mode="after")
    def _bound_toml_size(self) -> CandidateProfile:
        """Reject profiles whose serialised TOML body exceeds 64 KiB."""
        from core.profile.io import dumps

        try:
            body = dumps(self, "toml")
        except Exception:
            return self
        size = len(body.encode("utf-8"))
        if size > _PROFILE_MAX_TOML_BYTES:
            raise ValueError(
                f"profile too large: {size} bytes serialised "
                f"exceeds {_PROFILE_MAX_TOML_BYTES} byte limit",
            )
        return self

    candidateProfile: CandidateProfileSection = Field(
        default_factory=CandidateProfileSection,
        description="Top-line positioning (identity, summary, target roles, proof stack)",
    )
    core: SkillBucket = Field(
        default_factory=SkillBucket,
        description="Core (production-grade) skills",
    )
    secondary: SkillBucket = Field(
        default_factory=SkillBucket,
        description="Secondary / adjacent skills",
    )
    exploratory: SkillBucket = Field(
        default_factory=SkillBucket,
        description="Exploratory / out-of-scope skills",
    )
    transferable_skills: TransferableSkills = Field(
        default_factory=TransferableSkills,
        description="Skills you can ramp into given adjacent experience",
    )
    management: Management = Field(
        default_factory=Management,
        description="Management / leadership preferences",
    )
    hard_no: HardNo = Field(
        default_factory=HardNo,
        description="Absolute dealbreakers",
    )
    preferences: Preferences = Field(
        default_factory=Preferences,
        description="Preferred / avoided / favourite domains + work style",
    )
    weights: Weights = Field(
        default_factory=Weights,
        description="Scoring weights (penalty / risk / friction)",
    )
    personality: Personality = Field(
        default_factory=Personality,
        description="Personality / learning-style signals",
    )
    skill_levels: dict[str, Any] = Field(
        default_factory=dict,
        description="Per-skill level / years / notes (free-form)",
    )
    experience_history: ExperienceHistory = Field(
        default_factory=ExperienceHistory,
        description="Chronological experience history",
    )
    education_certs: EducationCerts = Field(
        default_factory=EducationCerts,
        description="Education & certifications",
    )
    psych_traits: PsychTraits = Field(
        default_factory=PsychTraits,
        description="Psychological traits / preferences",
    )
    filters: Filters = Field(
        default_factory=Filters,
        description="Title / text filters",
    )
    constraints: Constraints = Field(
        default_factory=Constraints,
        description="Hard constraints on work mode, geography, and salary",
    )
    avoid_stack: dict[str, str] = Field(
        default_factory=dict,
        description="Tech stack rejections (language -> reason slug)",
    )
    domain_focus: DomainFocus = Field(
        default_factory=DomainFocus,
        description="Primary / avoid domain focus lists",
    )
