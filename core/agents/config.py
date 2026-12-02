"""Pydantic settings for the autonomous-discovery agent (A-03).

Implements the blueprint's `[agent]` TOML surface — budgets, dedup
floors, scheduler weights, optional tool toggles, audit secret. A
model-level validator enforces the §14.2 invariant that
``dedup.cosine_threshold`` never drops below ``0.97``; raising it is
allowed for tuning, lowering it is rejected at construction time.

Design choice: A-02 already owns ``core.config.AgentSettings`` (the
``[agent.llm]`` fallback chain container). Rather than merge the A-03
surface into A-02's class — which would entangle the test matrix for
both tickets — ``AgentConfig`` lives next to the agent code and is
mounted onto ``core.config.Settings`` as an additive
``settings.agent_config`` field. A-02's ``settings.agent`` surface is
left untouched.

Behaviour bodies (TOML loader, env merging beyond pydantic defaults)
land in A-14. Scaffold only exposes pinned field shapes and the cosine
invariant.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class TavilySkipReason(StrEnum):
    """Reasons a Tavily call site may emit ``audit.write("tavily.skipped")``.

    Enumerated so operators reading ``agent_audit_entries`` can bucket
    skip causes without parsing free-form ``notes``. Uses :class:`StrEnum`
    so pydantic / JSON round-trips stay stable and ``isinstance(x, str)``
    checks (in audit writers) work transparently.
    """

    NO_KEY = "no_key"
    COST_CAP = "cost_cap"
    BUDGET_EXHAUSTED = "budget_exhausted"
    # MT-254: global + per-user wallet exhausted. Keeps the per-tick
    # ``BUDGET_EXHAUSTED`` signal distinct from the cross-tick wallet —
    # operators reading ``agent_audit_entries`` need to bucket "single
    # tick stuck" vs "ops daily ceiling hit" separately.
    GLOBAL_BUDGET_EXHAUSTED = "global_budget_exhausted"
    USER_BUDGET_EXHAUSTED = "user_budget_exhausted"
    CACHE_HIT = "cache_hit"
    FEATURE_FLAG_OFF = "feature_flag_off"
    RATE_LIMIT = "rate_limit"


class AgentBudgets(BaseSettings):
    """Tick- and session-level wall / token / HTTP ceilings (§12)."""

    tick_wall_seconds: int = 120
    tick_token_ceiling: int = 5000
    tick_http_ceiling: int = 500
    per_domain_qps: float = 1.0
    global_qps: float = 20.0
    session_wall_seconds: int = 3600
    session_token_ceiling: int = 50000
    session_http_ceiling: int = 5000

    model_config = SettingsConfigDict(
        env_prefix="AGENT_BUDGETS_",
        extra="ignore",
    )


class AgentDedup(BaseSettings):
    """Dedup floors + closure-phrase list (§6.1 / §6.3).

    ``cosine_threshold`` is a hard floor of ``0.97``. See
    :meth:`AgentConfig._validate_cosine_floor` — raising it is fine,
    lowering it is rejected.
    """

    cosine_threshold: float = 0.97
    freshness_half_life_days: int = 30
    closure_phrases: list[str] = Field(
        default_factory=lambda: [
            "no longer accepting",
            "position filled",
            "this role has been closed",
            "job has been filled",
            "position has been closed",
        ],
    )

    model_config = SettingsConfigDict(
        env_prefix="AGENT_DEDUP_",
        extra="ignore",
    )


class AgentAudit(BaseSettings):
    """HMAC-chain secret for ``agent_audit_entries`` (§11).

    Env-only (``AGENT_AUDIT_HMAC_SECRET``); there is no default. The
    audit writer resolves the key through
    :func:`core.agents.audit.hmac_secret_from_env`, which raises when the
    variable is unset.
    """

    hmac_secret: str = ""

    model_config = SettingsConfigDict(
        env_prefix="AGENT_AUDIT_",
        extra="ignore",
    )


class AgentScheduler(BaseSettings):
    """Weight vector for the §3.2 priority function.

    ``w_base`` is the per-task affinity that lifts every fresh task above
    ``priority_floor`` so a newly-seeded ``FIRE_QUERY`` (with no
    freshness / signal / hiring / yield / staleness metadata yet) does
    not get outweighed by the cost penalty and sink below the floor.
    """

    w_base: float = 10.0
    w_freshness: float = 1.0
    w_signal_strength: float = 1.0
    w_hiring_prob: float = 2.0
    w_yield_decay: float = 1.0
    w_staleness: float = 0.5
    w_cost: float = 1.5
    priority_floor: float = 0.1

    model_config = SettingsConfigDict(
        env_prefix="AGENT_SCHEDULER_",
        extra="ignore",
    )


#: Shown wherever agent web search is off because the user has no key.
TAVILY_NO_USER_KEY_MESSAGE = (
    "Web search is off: add your own Tavily API key in settings. "
    "Searches run only on your own key, never on a shared one."
)


def user_tavily_key(user_settings: dict[str, Any] | None) -> str | None:
    """Return the Tavily key stored in one user's settings row, or ``None``.

    The single place that reads the key from a ``user_settings`` row: the
    agent resolver below and the ``/settings/keys`` view both use it.
    """
    key = ((user_settings or {}).get("tavily_api_key") or "").strip()
    return key or None


class AgentTools(BaseSettings):
    """Optional external-tool toggles (§13 — Tavily retrieval).

    Agent web search runs only on the Tavily key the user stored in
    their own settings (``user_settings.tavily_api_key``). There is no
    installation-wide key: ``TAVILY_API_KEY``,
    ``AGENT_TOOLS_TAVILY_API_KEY`` and a ``tavily_api_key`` entry in
    ``settings.toml`` are all ignored. Without a user, or for a user
    with no key, the tool is off (:data:`TAVILY_NO_USER_KEY_MESSAGE`).

    ``tavily_enabled`` defaults to ``True`` so a user who pastes a key
    does not also have to flip a flag. Set it to ``False`` explicitly
    to disable the tool despite a stored key (useful for dry-run tests).
    """

    tavily_enabled: bool = True
    # T-507: two new Tavily call sites (boot_decomp fresh-news + fire_query
    # augment) are default-off until we see cost-per-call data. Both
    # respect ``TickBudget`` + the per-tick cap below. The explicit env
    # aliases (``AGENT_TAVILY_*``) override the ``AGENT_TOOLS_*`` prefix
    # so the ticket's documented env vars just work.
    tavily_boot_decomp: bool = Field(
        default=False,
        validation_alias="AGENT_TAVILY_BOOT_DECOMP",
    )
    tavily_fire_query_augment: bool = Field(
        default=False,
        validation_alias="AGENT_TAVILY_FIRE_QUERY_AUGMENT",
    )
    tavily_tick_call_cap: int = Field(
        default=20,
        validation_alias="AGENT_TAVILY_TICK_CALL_CAP",
    )

    model_config = SettingsConfigDict(
        env_prefix="AGENT_TOOLS_",
        extra="ignore",
        populate_by_name=True,
    )

    def tavily_key_for_user(self, user_id: Any | None) -> str | None:
        """Return ``user_id``'s own stored Tavily key, or ``None``.

        Every Tavily call site resolves its key here, so no caller can
        reach an installation-wide key.
        """
        resolved = self.resolve_tavily_key_with_source(user_id)
        return resolved[0] if resolved else None

    def resolve_tavily_key_with_source(
        self,
        user_id: Any | None = None,
    ) -> tuple[str, str] | None:
        """Return ``(key, "user")`` for ``user_id``'s own Tavily key.

        Returns ``None`` when ``user_id`` is ``None``, when the user has
        no key on file, or when the settings lookup fails. Environment
        variables and ``settings.toml`` are never consulted. The source
        label is kept for the T-507 boot-probe audit row.
        """
        if user_id is None:
            return None
        from core.settings_store import load_user_settings

        try:
            user = load_user_settings(user_id) or {}
        except Exception:
            return None
        from_user = user_tavily_key(user)
        if from_user:
            return from_user, "user"
        return None


class AgentSignals(BaseSettings):
    """Per-channel enable toggles for the §4 signal adapters (A-09).

    Attribute names mirror each adapter's ``kind`` ClassVar so
    :func:`core.agents.adapters.registry.get_enabled_signal_adapters`
    can resolve the flag via ``getattr(config.signals, kind)``. Missing
    attributes fall through to ``True`` in the registry so a new
    channel doesn't require a config shipment to light up.
    """

    funding_rss: bool = True
    hn_who_hiring: bool = True

    model_config = SettingsConfigDict(
        env_prefix="AGENT_SIGNALS_",
        extra="ignore",
    )


class AgentConfig(BaseSettings):
    """Runtime configuration for the discovery agent.

    Aggregates the five sub-settings objects plus the three
    coordinator-level knobs (``enabled``, ``mode``,
    ``tick_interval_seconds``). The real TOML loader lands in A-14;
    pydantic defaults suffice for the scaffold tests.
    """

    enabled: bool = False
    mode: Literal["daemon", "session"] = "daemon"
    tick_interval_seconds: int = 900
    budgets: AgentBudgets = Field(default_factory=AgentBudgets)
    dedup: AgentDedup = Field(default_factory=AgentDedup)
    audit: AgentAudit = Field(default_factory=AgentAudit)
    scheduler: AgentScheduler = Field(default_factory=AgentScheduler)
    tools: AgentTools = Field(default_factory=AgentTools)
    signals: AgentSignals = Field(default_factory=AgentSignals)

    # MT-04: fan-out skeleton. When True, every promoted ``job_listings``
    # row also enqueues a per-user score for every active user. v1 default
    # is False; MT-08 flips this on once tier-aware daily caps exist. The
    # env var is intentionally verbose to avoid accidental flips.
    fanout_to_all_users: bool = Field(
        default=False,
        validation_alias="HIREEX_AGENT__FANOUT_TO_ALL_USERS",
    )

    model_config = SettingsConfigDict(
        env_prefix="AGENT_",
        extra="ignore",
    )

    @model_validator(mode="after")
    def _validate_cosine_floor(self) -> AgentConfig:
        """Reject ``dedup.cosine_threshold`` below ``0.97`` (§14.2)."""
        if self.dedup.cosine_threshold < 0.97:
            raise ValueError(
                "AgentConfig.dedup.cosine_threshold below 0.97 is "
                "forbidden (blueprint §14.2). Raise the threshold if "
                "you must tune.",
            )
        return self


__all__ = (
    "TAVILY_NO_USER_KEY_MESSAGE",
    "AgentAudit",
    "AgentBudgets",
    "AgentConfig",
    "AgentDedup",
    "AgentScheduler",
    "AgentSignals",
    "AgentTools",
    "TavilySkipReason",
    "user_tavily_key",
)
