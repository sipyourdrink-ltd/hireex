"""Pydantic v2 models for the A-07 boot-decomposition probe.

Blueprint §2 defines the shape of the one-shot upfront plan the LLM
produces at agent init. The five sub-models describe each bucket of the
plan; :class:`BootPlan` aggregates them. :class:`BootInputs` is the
typed probe input — a frozen wrapper around the two TOML config dicts
(``candidate_profile`` + ``search_queries``) so the cache key is a
deterministic SHA-256 over the same bytes every boot.

All models use ``extra="ignore"`` on the output side so malformed LLM
keys do not crash the probe; the deterministic merge pass in
:mod:`core.agents.probes.boot_decomposition` then backfills any missing
buckets from the profile + search_queries TOML.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.profile.traits import strip_excluded_profile_traits


class SeedCompany(BaseModel):
    """One seed-company entry from the boot plan (§2)."""

    model_config = ConfigDict(extra="ignore")

    domain: str
    reason: str | None = None


class SeedQuery(BaseModel):
    """One seed-query entry — text + channel + intent (§2)."""

    model_config = ConfigDict(extra="ignore")

    text: str
    channel: str  # "web" (wired); "google" / "duckduckgo" are aliases
    intent: str = "primary target"


class SignalChannelSpec(BaseModel):
    """Polling spec for one signal channel (§2)."""

    model_config = ConfigDict(extra="ignore")

    kind: str
    poll_freq: str = "weekly"  # "hourly" | "daily" | "weekly" | "monthly"
    filter: str | None = None


class ExpansionRule(BaseModel):
    """One trigger→action expansion rule (§2)."""

    model_config = ConfigDict(extra="ignore")

    trigger: str
    action: str


class NegativeFilter(BaseModel):
    """One negative-filter bucket (e.g. ``title_blacklist``)."""

    model_config = ConfigDict(extra="ignore")

    kind: str  # "title_blacklist" | "company_blacklist" | ...
    patterns: list[str] = Field(default_factory=list)


class BootPlan(BaseModel):
    """Aggregate §2 plan: five buckets cached in ``agent_probes.output``.

    The probe guarantees every bucket is populated after the
    deterministic merge pass even if the LLM omits one or more of them.
    """

    model_config = ConfigDict(extra="ignore")

    seed_companies: list[SeedCompany] = Field(default_factory=list)
    seed_queries: list[SeedQuery] = Field(default_factory=list)
    signal_channels: list[SignalChannelSpec] = Field(default_factory=list)
    expansion_rules: list[ExpansionRule] = Field(default_factory=list)
    negative_filters: list[NegativeFilter] = Field(default_factory=list)


class BootInputs(BaseModel):
    """Frozen probe input — the two TOML configs as plain dicts.

    Frozen so the same inputs always canonicalize to the same bytes and
    therefore the same cache key. Construct once per boot and re-use.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    profile: dict[str, Any]
    search_queries: dict[str, Any]

    @field_validator("profile", mode="before")
    @classmethod
    def _drop_excluded_traits(cls, value: Any) -> Any:
        """Never pass psychological / health trait fields to the boot probe.

        The profile dict is read raw from TOML and rendered into the
        boot-decomposition prompt; see
        :func:`core.profile.traits.strip_excluded_profile_traits`.
        """
        return strip_excluded_profile_traits(value)


__all__ = (
    "BootInputs",
    "BootPlan",
    "ExpansionRule",
    "NegativeFilter",
    "SeedCompany",
    "SeedQuery",
    "SignalChannelSpec",
)
