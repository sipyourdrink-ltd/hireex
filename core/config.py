"""
Application configuration using Pydantic Settings.

Enforces configuration precedence:
- Secrets: .env overrides everything
- Non-secrets: settings.toml is authoritative, env overrides are ignored with warnings
- Defaults: class defaults as fallback
"""

import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Literal
from urllib.parse import urlparse
import warnings

from cachetools import TTLCache
from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
import tomli

# Local import — ``core.agents.config`` is self-contained and depends
# only on pydantic + pydantic_settings. Mounting the new AgentConfig
# here (ticket A-03) is additive: A-02's ``settings.agent`` is left
# untouched so the two surfaces coexist until A-14 consolidates them.
from core.agents.config import AgentConfig

# Module logger
logger = logging.getLogger(__name__)

# Track if we've already warned about env overrides to avoid spam
_warned_env_overrides = False


class DatabaseSettings(BaseSettings):
    """Database connection settings.

    MT-24: two roles share one Postgres instance. ``url`` carries the
    runtime app DSN (``app_user`` — RLS applies). ``maintenance_url``
    carries the privileged DSN (``app_admin`` — ``BYPASSRLS``) used by
    Alembic migrations and the in-process maintenance scheduler. When
    ``maintenance_url`` is unset we fall back to ``url`` verbatim — the
    auto-swap to ``app_admin`` was unsafe on fresh DBs (the role only
    materialises in the 0013 RLS migration; rewriting the user before
    the chain runs makes ``alembic upgrade head`` from empty fail with
    ``InvalidPasswordError``). Operators that genuinely need RLS bypass
    set ``HIREEX_DATABASE__MAINTENANCE_URL`` explicitly.
    """

    url: str = "postgresql+asyncpg://user:pass@localhost:5432/hireex"
    maintenance_url: str | None = None
    echo: bool = False
    pool_size: int = 10
    max_overflow: int = 20
    # MT-208: per-role pool sizing. The default (``runtime``) covers
    # every FastAPI worker; ``score`` is the long-running scoring loop
    # in flows/score.py — it benefits from a wider pool because a single
    # iteration spawns ``concurrent_requests`` simultaneous upserts.
    # ``maintenance`` retains a NullPool by default but the cap is
    # surfaced here so an operator can opt in without code changes.
    # ``pool_timeout_seconds`` drops to 10 s so a stuck pool fails fast
    # instead of stalling the request for a full minute (the previous
    # 60 s default queued every concurrent caller behind the saturating
    # request, then cascaded into the user-visible "transient DB error"
    # retry loop in ``get_session()``).
    score_pool_size: int = 30
    score_max_overflow: int = 30
    pool_timeout_seconds: int = 10

    model_config = SettingsConfigDict(env_prefix="HIREEX_DATABASE__")

    def resolved_maintenance_url(self) -> str:
        """Return the privileged DSN.

        Returns ``maintenance_url`` when explicitly configured (operator
        opt-in for RLS-bypass), otherwise the runtime ``url`` verbatim.
        See class docstring for the fresh-DB rationale.
        """
        return self.maintenance_url or self.url


class OpenRouterSettings(BaseSettings):
    """OpenRouter scoring-backend settings.

    Sole v1 LLM provider (ADR-002). Separate from :class:`LLMSettings`
    (which still carries legacy LangChain-era knobs retained for the
    transition window) to keep the new surface minimal and env-var
    only.
    """

    api_key: str = Field(default="")
    base_url: str = Field(default="https://openrouter.ai/api/v1")
    # Free-tier defaults; smoke-tested 2026-04-25. The cloaked
    # `openrouter/elephant-alpha` slug used until 2026-04-21 was
    # uncloaked as `inclusionai/ling-2.6-flash:free` — same model,
    # canonical name. Both 1.4-1.5s, valid strict JSON, no BYOK.
    # MT-31 will replace these hardcoded defaults with a daily
    # health-checked top-3 free pool.
    model_default: str = Field(default="inclusionai/ling-2.6-flash:free")
    model_fallback: str = Field(default="openai/gpt-oss-120b:free")
    # Prefilter volume is high; route it to a cheaper / faster model.
    # The 20B sibling is reliable and noticeably cheaper to run for OR.
    model_prefilter: str = Field(default="openai/gpt-oss-20b:free")
    # MT-16: master Management API key — authenticates per-user key
    # provisioning + revocation + ``/api/v1/generation/{id}`` cost
    # lookups. ``OPENROUTER_MANAGEMENT_KEY`` is the canonical env name;
    # the prefixed alias is accepted for symmetry with the rest of the
    # ``HIREEX_*`` namespace.
    management_key: str = Field(
        default="",
        validation_alias=AliasChoices(
            "OPENROUTER_MANAGEMENT_KEY",
            "HIREEX_OPENROUTER__MANAGEMENT_KEY",
        ),
    )
    # MT-86: hard cap on the cumulative billable wire spend a single
    # logical request can drive across the fallback chain. A flaky paid
    # chain (Sonnet 502 → Haiku 502 → GPT-5-mini 200) can otherwise
    # multiply OR cost N× per user click; the cap bails the walker
    # before crossing the line.
    fallback_chain_max_billable_cents: int = Field(default=5)
    # Optional app-attribution URL sent as ``HTTP-Referer`` on every
    # OpenRouter call (``OPENROUTER_HTTP_REFERER``). Typically the
    # deployment's public origin. The header is omitted when empty.
    http_referer: str = Field(default="")

    model_config = SettingsConfigDict(env_prefix="OPENROUTER_", extra="ignore")


class LLMSettings(BaseSettings):
    """LLM configuration settings."""

    # Working mode: "local" (Ollama) or "cloud" (OpenRouter/OpenAI)
    mode: str = "cloud"

    # Local settings (Ollama)
    local_base_url: str = "http://127.0.0.1:11434/v1"
    local_model: str = "deepseek-r1:1.5b"

    # Cloud settings (OpenRouter/OpenAI)
    base_url: str = "https://openrouter.ai/api/v1"
    model: str = "deepseek/deepseek-chat-v3.1:free"
    api_key: str | None = None

    # Common settings optimized for V3.1
    temperature: float = 0.1  # Deterministic scoring
    top_p: float = 0.9  # Recommended for V3.1
    max_tokens: int = 2000  # Reduced for efficiency
    seed: int | None = 42  # Fixed seed for reproducibility
    hf_token: str | None = None

    # OpenAI direct API key (legacy/optional surface).
    # Accept the canonical bare ``OPENAI_API_KEY`` env var (used by third-
    # party OpenAI SDKs) AND the prefixed ``HIREEX_LLM__OPENAI_API_KEY``
    # form so HireEx-flavoured ``.env`` files can be explicit. Used by
    # :class:`core.semantic.embedder.OpenAIEmbedder` and as a fallback for
    # ``llm.api_key`` when ``HIREEX_LLM__API_KEY`` is absent (see
    # ``_post_load_validation``). Empty / None disables OpenAI surfaces.
    openai_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "OPENAI_API_KEY",
            "HIREEX_LLM__OPENAI_API_KEY",
        ),
    )

    # OpenRouter provider routing preferences
    provider: dict[str, Any] | None = None
    openrouter_provider: str | None = None

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_LLM__",
        populate_by_name=True,
    )

    @property
    def effective_base_url(self) -> str:
        """Get the effective base URL based on mode."""
        return self.local_base_url if self.mode == "local" else self.base_url

    @property
    def effective_model(self) -> str:
        """Get the effective model based on mode."""
        return self.local_model if self.mode == "local" else self.model

    @property
    def needs_api_key(self) -> bool:
        """Check if API key is needed based on mode."""
        return self.mode == "cloud"


class PrefilterSettings(BaseSettings):
    """Prefilter configuration settings."""

    enabled: bool = False
    threshold: float = 0.45
    use_stoplist: bool = False
    stoplist_path: str = "config/job_filter.toml"
    timeout: int = 90
    concurrent: int = 4

    # Working mode: "local" (Ollama) or "cloud" (OpenRouter/OpenAI)
    mode: str = "local"

    # Local settings (Ollama)
    local_base_url: str = "http://127.0.0.1:11434/v1"
    local_model: str = "phi3.5:3.8b"

    # Cloud settings (OpenRouter/OpenAI) - fallback to main LLM settings
    base_url: str = ""
    model: str = ""
    # Secondary model used by OpenRouterBackend when the primary fails
    # (5xx / transport / validation). Empty string falls back to
    # ``settings.openrouter.model_fallback``.
    fallback_model: str = ""
    api_key: str | None = None

    # Common settings
    temperature: float = 0.1
    max_tokens: int = 4000

    model_config = SettingsConfigDict(env_prefix="HIREEX_PREFILTER__")

    def get_effective_settings(self, main_llm: LLMSettings) -> dict[str, Any]:
        """Get effective settings, falling back to main LLM settings when needed."""
        if self.mode == "local":
            return {
                "base_url": self.local_base_url,
                "model": self.local_model,
                "needs_api_key": False,
                "temperature": self.temperature,
                "max_tokens": self.max_tokens,
            }
        # cloud mode
        return {
            "base_url": self.base_url or main_llm.base_url,
            "model": self.model or main_llm.model,
            "needs_api_key": True,
            "api_key": self.api_key or main_llm.api_key,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }


class IngestionSettings(BaseSettings):
    """Data ingestion settings."""

    batch_size: int = 5
    max_retries: int = 3
    retry_delay: int = 5
    sources: list[str] = ["greenhouse", "lever", "ashby", "remoteok", "wwr"]
    min_batch_delay: int = 3
    max_batch_delay: int = 8
    default_limit: int = 10
    fetch_batch_size: int = 25
    process_concurrency: int = 12

    model_config = SettingsConfigDict(env_prefix="HIREEX_INGESTION__")


class ScoringSettings(BaseSettings):
    """Job scoring settings."""

    batch_size: int = 3
    concurrent_requests: int = 3
    timeout: int = 180
    min_description_length: int = 50

    # MT-07: cross-user score-reuse knobs. ``user_sim_threshold`` is the
    # cosine-similarity gate (0..1) for accepting a donor.
    # MT-127: raised from 0.92 → 0.95 because the original 0.92 was
    # tuned against a synthetic profile generator and is easily cleared
    # by real-world profile pairs that disagree on the unified score
    # (cross-stack engineers, senior-vs-junior pairs in the same
    # discipline). 0.95 sits at the cosine inflection point on the
    # real ``users`` table. Until MT-15-redo finishes the empirical
    # study, ``user_sim_shadow`` stays True AND the live-mode
    # short-circuit additionally requires audit-data clearance (see
    # ``user_sim_min_audit_rows`` / ``user_sim_max_disagreement``).
    user_sim_threshold: float = 0.95
    user_sim_shadow: bool = True

    # MT-127: live-mode safety gates. The reuse short-circuit refuses
    # to fire until ``score_reuse_audit`` has accumulated at least
    # ``user_sim_min_audit_rows`` shadow-mode rows AND the mean
    # absolute |Δunified| over the last N rows stays below
    # ``user_sim_max_disagreement``. Both knobs are env-tunable so an
    # operator can tighten / loosen them without a redeploy.
    #
    # MT-802: lowered default 1000 → 20 for cold-start. The audit table
    # was empty in observed prod state so the gate failed closed and
    # every score went through the LLM. ``HIREEX_SCORE_REUSE_MIN_AUDIT_ROWS``
    # is a flat-prefix override so an operator can bump the threshold
    # back up once we have signal — without renaming the existing
    # ``HIREEX_SCORING__USER_SIM_MIN_AUDIT_ROWS`` variable.
    user_sim_min_audit_rows: int = Field(
        default=20,
        validation_alias=AliasChoices(
            "HIREEX_SCORE_REUSE_MIN_AUDIT_ROWS",
            "HIREEX_SCORING__USER_SIM_MIN_AUDIT_ROWS",
        ),
    )
    user_sim_max_disagreement: float = 0.5

    model_config = SettingsConfigDict(env_prefix="HIREEX_SCORING__")


class APISettings(BaseSettings):
    """API server settings."""

    host: str = "0.0.0.0"
    port: int = 8000
    debug: bool = True

    model_config = SettingsConfigDict(env_prefix="HIREEX_API__")


class KeysSettings(BaseSettings):
    """API key management settings."""

    source: str = "db"  # "db" or "json"
    json_path: str = "rebirth/config/keys.json"

    model_config = SettingsConfigDict(env_prefix="HIREEX_KEYS__")


class HttpSettings(BaseSettings):
    """Outbound HTTP identity for every job-source and signal fetch.

    ``contact`` is an operator-chosen contact string (a URL or an email
    address) appended to the User-Agent as ``(+<contact>)`` so upstream
    operators can reach whoever runs this instance. Instance-wide and
    env-only (``HIREEX_HTTP__CONTACT``); empty by default, in which case
    the User-Agent is just ``HireEx/<version>``. Built by
    :func:`core.utils.user_agent.user_agent`.
    """

    contact: str = ""

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_HTTP__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


class FiltersSettings(BaseSettings):
    """Pre-LLM filter knobs (``[filters]`` in settings.toml)."""

    # RapidFuzz WRatio floor for title-vs-query relevance. 35 keeps only the
    # utter-nonsense floor; the LLM scorer does the real judgment.
    fuzz_threshold: int = 35

    model_config = SettingsConfigDict(env_prefix="HIREEX_FILTERS__", extra="allow")


class AgentLLMSettings(BaseSettings):
    """Agent-scoped LLM configuration (ticket A-02).

    ``fallback_chain`` is the ordered list of OpenRouter model IDs that
    :meth:`core.llm.backends.openrouter.OpenRouterBackend.complete_chain`
    walks on retryable failure. Position 0 is tried first. All entries
    MUST be free OpenRouter models (``:free`` suffix) per the epic's
    hard-constraint #1.
    """

    # MT-939: lead with the most reliable JSON-output models. Pre-MT-939
    # the chain led with ``nvidia/nemotron-3-super-120b-a12b:free`` which
    # routinely returns prose-only responses — onboarding extraction
    # bounced to a "Try again" toast for every fresh user because the
    # text-chain walker only escalated tiers on transport / 5xx errors,
    # not on a 200-with-no-JSON-block. Re-ordered so the chain leads
    # with ``openai/gpt-oss-120b:free`` (best instruction-following on
    # the OR free pool per 2026-04-30 smoke), keeps the legacy nemotron
    # entry as a deeper fallback, and the JSON-block validator wired
    # into ``complete_text_chain`` ensures a content-broken 200 walks
    # to the next tier.
    fallback_chain: list[str] = Field(
        default_factory=lambda: [
            "openai/gpt-oss-120b:free",
            "inclusionai/ling-2.6-1t:free",
            "tencent/hy3-preview:free",
            "nvidia/nemotron-3-super-120b-a12b:free",
            "z-ai/glm-4.5-air:free",
        ],
    )

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_AGENT__LLM__",
        extra="ignore",
    )


class AgentSettings(BaseSettings):
    """Top-level container for the agent subsystem (ticket A-02+)."""

    llm: AgentLLMSettings = Field(default_factory=AgentLLMSettings)

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_AGENT__",
        extra="allow",
    )


class AuthSettings(BaseSettings):
    """Auth + multi-tenancy bootstrap (MT-02 + MT-03 + P1-cookie).

    GoTrue (MT-02). ``gotrue_url`` points at the GoTrue sidecar
    (``http://auth:9999`` in compose; localhost when running the API
    outside docker). ``jwt_secret`` MUST match the GoTrue container's
    ``GOTRUE_JWT_SECRET`` so HS256 signature verification succeeds.

    P1-cookie. Session-cookie attributes are resolved through ONE
    helper — :meth:`cookie_attrs` — so every set_cookie/delete_cookie
    site lands the same combination. The resolution table:

    * PROD HTTPS, no ``cookie_domain`` → ``__Host-hireex-session``,
      no Domain, Path=/, Secure, HttpOnly, SameSite=Lax.
    * PROD HTTPS with ``cookie_domain=.example.com`` → bare
      ``hireex-session``, Domain set, Path=/, Secure, HttpOnly,
      SameSite=Lax.
    * DEV ``http://localhost`` → bare ``hireex-session``, no Domain,
      no Secure, HttpOnly, SameSite=Lax.
    * Anything else (e.g. ``__Host-`` with Domain, SameSite=None,
      Secure=False on a domain deploy) → :meth:`cookie_attrs` raises
      ``ValueError`` — better than silently shipping a cookie the
      browser will drop.

    SameSite is pinned to ``Lax``: the magic-link callback is a
    top-level POST from our own form, but Strict has bitten cross-site
    POSTs in the wild; Lax stays correct. SameSite=None would require
    Secure and is unrelated to our flows, so we refuse it.

    Bootstrap (MT-03). ``default_user`` is the legacy admin email
    injected at every site that cannot yet supply a real ``user_id``
    (Alembic, db-engine warm-up, CLI without ``--user-id``).
    ``strict_user_config=true`` flips the per-user TOML loaders from
    "warn-and-fall-back" to raising ``FileNotFoundError`` so staging
    can surface every missed call site as a hard error.
    """

    # GoTrue (MT-02)
    gotrue_url: str = Field(default="http://auth:9999")
    gotrue_anon_key: str = Field(default="")
    jwt_secret: str = Field(default="")
    jwt_leeway_seconds: int = Field(default=60)
    cookie_name: str = Field(default="hireex-session")
    cookie_domain: str | None = Field(default=None)
    cookie_secure: bool = Field(default=True)
    # SameSite pinned to ``lax``. ``strict`` blocks the magic-link
    # cross-site POST in some flows; ``none`` would require Secure and
    # opens up to CSRF without the redirect-source guarantee Lax gives
    # us. ``cookie_attrs`` REFUSES to emit a cookie when this value is
    # not ``lax`` (or ``strict`` if an operator pins it explicitly).
    cookie_samesite: str = Field(default="lax")

    # Bootstrap / legacy admin (MT-03). Only a local identifier for the
    # per-user TOML lookup (``config/user_settings/<slug>.toml``); no
    # mail is ever sent to it. Override with ``HIREEX_AUTH__DEFAULT_USER``.
    default_user: str = "admin@example.com"
    strict_user_config: bool = False

    # MT-502 — XFF trust list. ONLY honour ``X-Forwarded-For`` /
    # ``X-Real-IP`` when the connecting peer (`request.client.host`)
    # falls inside one of these CIDRs. An empty list means "do not
    # trust the header at all" — the rate limiters and the audit row
    # use the raw connecting IP. Operators behind Caddy / Cloudflare
    # MUST list the proxy's CIDR here AND launch uvicorn with
    # ``--proxy-headers --forwarded-allow-ips=<that CIDR>`` so the
    # client.host rewrite path stays consistent. Defaults to ``[]``
    # (closed) so a misconfigured deploy fails toward the safer
    # behaviour (no spoof window) instead of silently downgrading.
    trusted_proxy_cidrs: list[str] = Field(default_factory=list)

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_AUTH__",
        extra="ignore",
    )

    # ----- Canonical cookie-shape resolution (single source of truth) -----

    # Cookie names allowed to ride the host-only ``__Host-`` prefix. The
    # base name MUST match this exactly — operators who pin a custom
    # ``cookie_name`` keep the bare form regardless of the secure flag
    # (the prefix is meaningful only against ``hireex-session``).
    _HOST_PREFIX_BASE: str = "hireex-session"
    _HOST_PREFIX: str = "__Host-"

    @property
    def effective_cookie_name(self) -> str:
        """Return the cookie name that will be written on the configured deploy.

        Mirrors :meth:`resolve_cookie_name` against the configured
        ``cookie_secure`` so callers without a request in scope (health
        probes, CLI tools) still see the prod-correct shape. Browser
        rules:

        * ``__Host-`` prefix REQUIRES ``Secure`` AND no ``Domain``.
        * Domain-scoped deploys cannot wear the prefix.
        """
        return self.resolve_cookie_name(secure=self.cookie_secure)

    def resolve_cookie_name(self, *, secure: bool) -> str:
        """Return the cookie name appropriate for the runtime ``Secure`` flag.

        Args:
            secure: Whether the response will set the ``Secure`` attribute.
                Browsers refuse a ``__Host-`` cookie that lacks ``Secure``
                or carries a ``Domain`` attribute; pass the actual
                runtime value here so the chosen name and flags agree.

        Returns:
            ``__Host-hireex-session`` when ``Secure`` will be emitted,
            no ``Domain`` is configured, AND the operator has not pinned
            a custom ``cookie_name``; otherwise the configured
            ``cookie_name`` verbatim.
        """
        if (
            secure
            and not self.cookie_domain
            and self.cookie_name == self._HOST_PREFIX_BASE
        ):
            return f"{self._HOST_PREFIX}{self._HOST_PREFIX_BASE}"
        return self.cookie_name

    def cookie_attrs(self, *, secure: bool) -> dict[str, Any]:
        """Return the canonical attribute bag for every session cookie write.

        This is the single source of truth for the session cookie shape.
        Every ``set_cookie`` / ``delete_cookie`` call against the
        session cookie MUST go through this method so the three valid
        deploy shapes (prod-host-only / prod-domain / dev-localhost)
        ship a coherent set of attributes.

        Args:
            secure: The effective ``Secure`` flag for THIS request — the
                caller is responsible for resolving this from the
                request URL (HTTPS scheme + non-localhost host) before
                calling. See ``api.routes.auth._resolve_cookie_secure``.

        Returns:
            Mapping with these keys, ready to splat into FastAPI's
            ``response.set_cookie(value=…, **attrs)`` /
            ``response.delete_cookie(**attrs)``:

                * ``key`` — cookie name (prefixed or bare)
                * ``domain`` — ``cookie_domain`` or ``None``
                * ``path`` — always ``"/"``
                * ``secure`` — the resolved flag
                * ``httponly`` — always ``True``
                * ``samesite`` — ``"lax"`` (or ``"strict"``)

        Raises:
            ValueError: If the resulting combination is nonsensical
                (e.g. ``__Host-`` prefix with a Domain attribute,
                missing SameSite, ``__Host-`` without Secure). The
                caller should NOT swallow this — better to fail the
                request than silently land a cookie the browser drops.
        """
        name = self.resolve_cookie_name(secure=secure)
        domain = self.cookie_domain or None
        samesite = (self.cookie_samesite or "").strip().lower()

        # Refuse SameSite=None outright — every flow we have is
        # first-party, and SameSite=None requires Secure (which dev
        # cannot supply). Refuse anything truthy that isn't a valid
        # value so a typo (``"laz"``) trips here, not in the browser.
        if samesite not in {"lax", "strict"}:
            raise ValueError(
                "AuthSettings.cookie_samesite must be 'lax' or 'strict' "
                f"(got {self.cookie_samesite!r}). SameSite=None is "
                "rejected: every HireEx flow is first-party.",
            )

        is_host_prefixed = name.startswith(self._HOST_PREFIX)
        if is_host_prefixed and domain is not None:
            raise ValueError(
                f"Cookie name {name!r} carries the __Host- prefix but "
                f"cookie_domain={domain!r} is set. The browser refuses "
                "this combination. Either drop the domain (host-only "
                "deploy) or pin cookie_name without the prefix.",
            )
        if is_host_prefixed and not secure:
            raise ValueError(
                f"Cookie name {name!r} carries the __Host- prefix but "
                "Secure is False. Browsers silently drop a non-Secure "
                "__Host- cookie — call resolve_cookie_name(secure=False) "
                "first so the bare name is emitted on dev http://.",
            )

        return {
            "key": name,
            "domain": domain,
            "path": "/",
            "secure": secure,
            "httponly": True,
            "samesite": samesite,
        }

    def validate_runtime(self) -> None:
        """Bail at startup on a configuration the browser will reject.

        Exercises :meth:`cookie_attrs` against the ``cookie_secure`` /
        ``cookie_domain`` / ``cookie_name`` / ``cookie_samesite`` matrix
        the operator has actually pinned — both the secure and the
        non-secure resolution path — so a misconfig surfaces before any
        request lands rather than silently dropping every cookie in
        prod.

        MT-641: also assert that ``jwt_secret`` is non-empty when the
        ``GOTRUE_JWT_SECRET`` env var is set on this container. Drift
        between the api and the gotrue container's JWT secrets logs
        every user out and breaks every magic link; a missing api-
        side secret is the most common drift shape (operator rotated
        the gotrue env but forgot to mirror it into ``HIREEX_ENV``,
        the deploy clobbered the host ``.env``, api now reads
        ``""``). We log an error and refuse to boot rather than
        silently 401 every callback.

        Raises:
            ValueError: When :meth:`cookie_attrs` would refuse to set a
                cookie under either branch the request resolver might
                pick (the secure path uses :attr:`cookie_secure`; the
                dev path is ``False``). The error chain points at the
                offending attribute combination.
        """
        # Secure path — what production will actually emit. Wrapped so
        # the failure log line names the surface that's broken.
        try:
            self.cookie_attrs(secure=self.cookie_secure)
        except ValueError as exc:
            raise ValueError(
                f"AuthSettings.cookie_attrs(secure={self.cookie_secure}) "
                f"refuses configured combination: {exc}",
            ) from exc

        # Dev path — http://localhost flips Secure OFF on the request
        # resolver; make sure that path is also coherent so a dev box
        # does not silently drop the cookie either. Only relevant when
        # the secure-path config is host-only (no domain) AND uses the
        # default cookie name; otherwise the dev resolution collapses
        # to the same attribute bag we just validated.
        if self.cookie_secure and not self.cookie_domain:
            try:
                self.cookie_attrs(secure=False)
            except ValueError as exc:
                raise ValueError(
                    "AuthSettings.cookie_attrs(secure=False) refuses "
                    f"the dev fallback: {exc}",
                ) from exc

        # MT-641: emit a structured signal when the api-side secret
        # is empty but the deploy environment looks like it should
        # carry one. We do NOT fail boot on an empty value because
        # local-dev / CI runs may legitimately ship without a secret;
        # production wiring sets ``GOTRUE_JWT_SECRET`` so the warn
        # fires for the right cohort.
        gotrue_env_secret = os.environ.get("GOTRUE_JWT_SECRET", "")
        if gotrue_env_secret and not self.jwt_secret:
            logger.error(
                "auth.jwt_secret_missing — GOTRUE_JWT_SECRET is set "
                "but ``settings.auth.jwt_secret`` is empty; magic-link "
                "callbacks will 401 until ``HIREEX_AUTH__JWT_SECRET`` is "
                "populated. MT-641 drift detector. See "
                "dev/runbooks/secret-rotation.md.",
            )
        elif (
            gotrue_env_secret
            and self.jwt_secret
            and gotrue_env_secret != self.jwt_secret
        ):
            logger.error(
                "auth.jwt_secret_drift — GOTRUE_JWT_SECRET (%d chars) "
                "and HIREEX_AUTH__JWT_SECRET (%d chars) differ; every "
                "magic-link callback will 401 until aligned. MT-641.",
                len(gotrue_env_secret),
                len(self.jwt_secret),
            )

    @property
    def default_user_email(self) -> str:
        """Alias for ``default_user``; reserved for MT-04 caller cleanup."""
        return self.default_user


class BenchSettings(BaseSettings):
    """Benchmark-database settings (MT-17 — typed surface for bench scripts).

    Replaces the bare ``HIREEX_BENCH_DB_URL`` ``os.getenv`` lookup in
    ``scripts/bench_stats_aggregate.py``. ``db_url`` is empty by default;
    callers fall back to a docker-compose-shaped DSN when unset.
    """

    db_url: str = Field(default="")

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_BENCH_",
        extra="ignore",
    )


class LocalDbSettings(BaseSettings):
    """Local Postgres-tooling overrides (MT-17 — typed surface).

    Replaces the five bare ``LOCAL_DB_*`` ``os.getenv`` lookups in
    ``scripts/local_db_ops.py``. All fields are optional; the script's
    fallback inference (parse ``HIREEX_DATABASE__URL`` then compose
    defaults) still applies when these are unset. ``port`` is a string
    so absence (``None``) and "0" both mean "not set" without forcing
    every caller to coerce.
    """

    host: str | None = Field(default=None)
    port: str | None = Field(default=None)
    user: str | None = Field(default=None)
    password: str | None = Field(default=None)
    name: str | None = Field(default=None)

    model_config = SettingsConfigDict(
        env_prefix="LOCAL_DB_",
        extra="ignore",
    )


class BillingSettings(BaseSettings):
    """Billing-provider settings (MT-09).

    ``provider`` selects the payment integration and defaults to
    ``"none"``: billing is disabled, no payment processor is built, the
    checkout / portal routes answer "billing disabled" and every webhook
    route rejects deliveries. Operators who want paid plans set
    ``HIREEX_BILLING__PROVIDER`` explicitly.

    With ``provider="lemonsqueezy"`` the ``LEMONSQUEEZY_*`` env vars
    supply the API key, webhook secret and store id (the store id is
    required in that mode). Variant ids stay empty until the operator
    runs ``scripts/seed_lemonsqueezy.py`` against their own store and
    exports the ids it prints.
    """

    provider: Literal["none", "lemonsqueezy", "manual"] = Field(default="none")
    api_key: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_API_KEY",
            "HIREEX_BILLING__API_KEY",
        ),
    )
    webhook_secret: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_WEBHOOK_SECRET",
            "HIREEX_BILLING__WEBHOOK_SECRET",
        ),
    )
    # No default: an operator running Lemon Squeezy supplies their own
    # store id. Required only when ``provider == "lemonsqueezy"`` (see
    # ``_require_store_id_for_lemonsqueezy``).
    store_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_STORE_ID",
            "HIREEX_BILLING__STORE_ID",
        ),
    )
    plus_variant_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_PLUS_VARIANT_ID",
            "HIREEX_BILLING__PLUS_VARIANT_ID",
        ),
    )
    pro_variant_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_PRO_VARIANT_ID",
            "HIREEX_BILLING__PRO_VARIANT_ID",
        ),
    )
    topup_5_variant_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_TOPUP_5_VARIANT_ID",
            "HIREEX_BILLING__TOPUP_5_VARIANT_ID",
        ),
    )
    topup_10_variant_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_TOPUP_10_VARIANT_ID",
            "HIREEX_BILLING__TOPUP_10_VARIANT_ID",
        ),
    )
    topup_25_variant_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_TOPUP_25_VARIANT_ID",
            "HIREEX_BILLING__TOPUP_25_VARIANT_ID",
        ),
    )
    # MT-25 Lever 3: $50 top-up tier.
    topup_50_variant_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_TOPUP_50_VARIANT_ID",
            "HIREEX_BILLING__TOPUP_50_VARIANT_ID",
        ),
    )
    api_base: str = Field(default="https://api.lemonsqueezy.com/v1")
    portal_return_url: str = Field(
        default="http://localhost:3000/account",
    )
    checkout_success_url: str = Field(
        default="http://localhost:3000/account?upgrade=success",
    )
    checkout_cancel_url: str = Field(
        default="http://localhost:3000/account?upgrade=cancel",
    )
    # MT-25 Lever 2: Plus users may "taste" Pro models up to this many
    # calls in cycle 1 (default 30). Decays per ``plus_pro_taster_decay``
    # across subsequent cycles. Reset to 0 by the MT-13 monthly-credit
    # refill cron at the cycle boundary.
    plus_pro_taster_quota: int = Field(default=30, ge=0)
    # Decay schedule (cycle-1, cycle-2, cycle-3+). The drop at cycle 3
    # is the engineered cliff that converts "I get enough tastings" into
    # upgrade pressure. Stored as a tuple; env override via JSON list.
    plus_pro_taster_decay: tuple[int, int, int] = Field(
        default=(30, 20, 10),
    )
    # Optional second Pro variant id, kept separate from
    # ``pro_variant_id`` so an operator can run a price transition.
    # Empty unless the operator sets ``LEMONSQUEEZY_PRO_29_VARIANT_ID``.
    pro_29_variant_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_PRO_29_VARIANT_ID",
            "HIREEX_BILLING__PRO_29_VARIANT_ID",
        ),
    )
    # MT-51 Nerd Pack addon: the LS variant id for the standalone
    # ``nerd_pack`` subscription. When the LS webhook resolves a
    # subscription event whose variant_id matches, the handler flips
    # ``users.has_nerd_pack`` instead of touching ``users.plan``.
    nerd_pack_variant_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "LEMONSQUEEZY_NERD_PACK_VARIANT_ID",
            "HIREEX_BILLING__NERD_PACK_VARIANT_ID",
        ),
    )
    # Operator-set price metadata for the addon; 0 means "not configured".
    nerd_pack_price_cents: int = Field(default=0, ge=0)
    nerd_pack_bundle_discount_bps: int = Field(default=0, ge=0, le=10_000)

    # MT-893: cost-canary thresholds. Pre-fix the canary's
    # ``_CANARY_THRESHOLD_CENTS = 100`` (= $1) was a hardcoded module
    # constant; a 50¢/day slow leak sat just under the line and persisted
    # for weeks without firing. Operators now tune both the per-day
    # breach and the cumulative 7-day breach via env without a code push.
    #
    # ``cost_canary_threshold_cents`` — fires when ANY single day's
    # ``unfunded_cents`` (= ``sum(actual) - sum(charged)``) exceeds the
    # cap. Default keeps the legacy v0 100¢ / day so deployments without
    # the env var behave identically.
    #
    # ``cost_canary_cumulative_threshold_cents`` — NEW. Fires when the
    # 7-day window's ``sum(unfunded)`` exceeds the cap, even when no
    # individual day breached. Catches slow drips (e.g. 50¢/day for 30
    # days = $15 lost). Default 500¢ (= $5) — five times the daily cap
    # over the same window keeps the noise floor low at alpha volumes.
    cost_canary_threshold_cents: int = Field(
        default=100,
        ge=0,
        validation_alias=AliasChoices(
            "HIREEX_COST_CANARY__DAILY_BREACH_CENTS",
            "HIREEX_BILLING__COST_CANARY_THRESHOLD_CENTS",
        ),
    )
    cost_canary_cumulative_threshold_cents: int = Field(
        default=500,
        ge=0,
        validation_alias=AliasChoices(
            "HIREEX_COST_CANARY__CUMULATIVE_BREACH_CENTS",
            "HIREEX_BILLING__COST_CANARY_CUMULATIVE_THRESHOLD_CENTS",
        ),
    )

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_BILLING__",
        extra="ignore",
        populate_by_name=True,
    )

    @field_validator("provider", mode="before")
    @classmethod
    def _normalise_provider(cls, value: object) -> object:
        """Accept ``HIREEX_BILLING__PROVIDER`` case-insensitively; blank → none."""
        if value is None:
            return "none"
        if isinstance(value, str):
            cleaned = value.strip().lower()
            return cleaned or "none"
        return value

    @model_validator(mode="after")
    def _require_store_id_for_lemonsqueezy(self) -> "BillingSettings":
        """Lemon Squeezy needs the operator's own store id; nothing else does."""
        if self.provider == "lemonsqueezy" and not self.store_id.strip():
            raise ValueError(
                "HIREEX_BILLING__PROVIDER=lemonsqueezy requires "
                "LEMONSQUEEZY_STORE_ID (or HIREEX_BILLING__STORE_ID) to be set.",
            )
        return self

    @property
    def enabled(self) -> bool:
        """``True`` when a billing provider is configured (not ``"none"``)."""
        return self.provider != "none"


class AdminSettings(BaseSettings):
    """Operator-side knobs (MT-19): preflight gate + ultra-admin allowlist.

    The ultra-admin allowlist is env-pinned (NOT a DB row) so a
    compromised admin row cannot self-promote to ultra-admin and
    drain the wallet ledger via the destructive endpoints. The
    allowlist is mirrored onto ``users.is_ultra_admin`` at first login
    so ``require_ultra_admin`` can short-circuit on the row, but the
    env value is the authoritative source on every read.

    ``mode`` defaults to ``preflight`` so a fresh deploy ships behind
    the invite-only gate. The operator flips it via the admin Settings
    tab (writes ``app_settings.mode = "live"``); on read the env wins
    when set, else the DB, else this default.
    """

    # Env-driven only (``HIREEX_ADMIN__ULTRA_ADMINS`` as a JSON list).
    # Empty by default: a fresh deploy has no ultra-admin until the
    # operator names one explicitly.
    ultra_admins: list[str] = Field(default_factory=list)
    mode: Literal["preflight", "live"] = "preflight"
    # Bulk-send pacing (Resend free tier ceiling: 100/day, 50 in the first
    # hour). The send loop chunks at ``bulk_chunk_size`` per batch with
    # ``bulk_chunk_pause_seconds`` between batches; the daily ceiling is a
    # belt-and-brace check the route enforces before enqueueing.
    bulk_chunk_size: int = 25
    bulk_chunk_pause_seconds: int = 60
    daily_send_cap: int = 100

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_ADMIN__",
        extra="ignore",
    )


class ResendSettings(BaseSettings):
    """Direct Resend HTTP API client config (MT-19 — preflight emails).

    GoTrue still owns the magic-link send (it talks to Resend over SMTP).
    The preflight "we'll be in touch" + the polite-decline email go
    through Resend's REST API directly so the route stays in control of
    subject + body without round-tripping through GoTrue templates.
    """

    api_key: str = Field(
        default="",
        validation_alias=AliasChoices(
            "RESEND_API_KEY",
            "HIREEX_RESEND__API_KEY",
        ),
    )
    api_base: str = Field(default="https://api.resend.com")
    # Sender identity. No default: the operator sets an address on a
    # domain they have verified with their mail provider. While empty,
    # :func:`core.admin.email_client.post_resend` refuses to send.
    from_address: str = Field(
        default="",
        validation_alias=AliasChoices(
            "RESEND_FROM",
            "HIREEX_RESEND__FROM_ADDRESS",
        ),
    )
    # Optional ``Reply-To`` header. Omitted from outgoing mail when empty.
    reply_to: str = Field(default="")
    # Optional support address shown in the footer of branded mail
    # ("Questions? <address>"). The footer line is omitted when empty.
    support_address: str = Field(default="")
    # Optional ``mailto:`` target for the ``List-Unsubscribe`` header.
    # When empty only the one-click HTTPS unsubscribe URL is advertised.
    unsubscribe_address: str = Field(default="")
    # MT-631: Svix-style webhook signing secret. Resend prefixes it
    # ``whsec_…`` and signs every webhook delivery (used for bounces /
    # complaints / delivered events). When empty the route returns 503
    # — refusing to ingest unsigned events is safer than treating an
    # unsigned bounce as authoritative and suppressing a real user.
    webhook_secret: str = Field(
        default="",
        validation_alias=AliasChoices(
            "RESEND_WEBHOOK_SECRET",
            "HIREEX_RESEND__WEBHOOK_SECRET",
        ),
    )

    # MT-904: optional pin for the Resend api-key id the SMTP creds also
    # belong to. Boot-time self-check (``verify_resend_account``) compares
    # the resolved id from ``GET /api-keys`` against this value and fails
    # the probe with ``reason="account_mismatch"`` on drift. Empty (the
    # default) keeps the single-account deploy working — the probe still
    # asserts the configured ``from_address`` domain is verified, just
    # without the cross-key identity check. Operators flip this on once
    # they want hard guarantees that a follow-up ops change cannot point
    # the REST key at a different Resend dashboard than the GoTrue SMTP
    # creds; the value is the api-key id Resend surfaces in its dashboard
    # (e.g. ``9aa1...``).
    smtp_account_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "RESEND_SMTP_ACCOUNT_ID",
            "HIREEX_RESEND__SMTP_ACCOUNT_ID",
        ),
    )

    # MT-904: when ``True`` the boot-time probe writes a structured log
    # but never blocks app start. ``False`` is reserved for future use —
    # today the probe is always non-blocking because a Resend hiccup
    # during a deploy must not strand the API. Surfacing the knob keeps
    # the contract explicit and lets ops toggle behaviour through env
    # without a redeploy if Resend's stability profile changes.
    boot_probe_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "RESEND_BOOT_PROBE_ENABLED",
            "HIREEX_RESEND__BOOT_PROBE_ENABLED",
        ),
    )

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_RESEND__",
        extra="ignore",
    )


class WebSettings(BaseSettings):
    """Frontend-facing surface settings — MT-02.

    ``public_origin`` is the Next.js host that browsers reach (used by
    ``/auth/callback`` to set the session cookie + redirect on success).
    The default is the local dev origin; deployments set
    ``HIREEX_WEB__PUBLIC_ORIGIN`` to their own host.
    """

    public_origin: str = Field(default="http://localhost:3000")
    cors_dev: bool = Field(default=True)
    # MT-191: ``env`` is surfaced on Sentry events as the ``environment``
    # tag. ``"prod"`` / ``"staging"`` / ``"dev"`` — operators set it via
    # ``HIREEX_WEB__ENV`` in compose env files.
    env: str = Field(default="dev")

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_WEB__",
        extra="ignore",
    )


class ObservabilitySettings(BaseSettings):
    """Error tracking + on-call alerts + retention knobs (MT-191..199).

    Every field is optional with safe defaults. When ``sentry_dsn`` is
    empty the SDK is a no-op (local dev / CI build); when
    ``oncall_email`` is empty the alert dispatcher logs but does not
    send. Operators flip the knobs via env vars under the
    ``HIREEX_OBSERVABILITY__`` namespace.
    """

    # MT-191 — Sentry / Glitchtip DSN.
    sentry_dsn: str = Field(
        default="",
        validation_alias=AliasChoices(
            "HIREEX_OBSERVABILITY__SENTRY_DSN",
            "SENTRY_DSN",
        ),
    )
    # MT-191 — performance traces sampling rate (0..1).
    traces_sample_rate: float = Field(default=0.05)
    # MT-195 — operator email for cron-failure alerts. Reuses the
    # cost-canary alias so on-call inbox does not fan out unnecessarily.
    oncall_email: str = Field(
        default="",
        validation_alias=AliasChoices(
            "HIREEX_OBSERVABILITY__ONCALL_EMAIL",
            "HIREEX_COST_CANARY__EMAIL",
        ),
    )
    # MT-195 — optional Slack webhook URL; out-of-scope for v1 alerts.
    slack_webhook: str = Field(
        default="",
        validation_alias=AliasChoices("HIREEX_OBSERVABILITY__SLACK_WEBHOOK"),
    )
    # MT-196 — admin_audit retention is operator-tunable; SOC2 baseline
    # is 7 y for some events, so the operator can stretch it.
    admin_audit_retention_days: int = Field(default=730)

    model_config = SettingsConfigDict(
        env_prefix="HIREEX_OBSERVABILITY__",
        extra="ignore",
    )


class Settings(BaseSettings):
    """Top-level application settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        env_prefix="HIREEX_",
        extra="allow",
    )

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    openrouter: OpenRouterSettings = Field(default_factory=OpenRouterSettings)
    ingestion: IngestionSettings = Field(default_factory=IngestionSettings)
    scoring: ScoringSettings = Field(default_factory=ScoringSettings)
    prefilter: PrefilterSettings = Field(default_factory=PrefilterSettings)
    api: APISettings = Field(default_factory=APISettings)
    keys: KeysSettings = Field(default_factory=KeysSettings)
    http: HttpSettings = Field(default_factory=HttpSettings)
    filters: FiltersSettings = Field(default_factory=FiltersSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    # Ticket A-03: additive mount of AgentConfig (budgets / dedup /
    # scheduler / tools / audit). A-02's ``settings.agent`` is left as
    # the fallback-chain container; A-14 will wire TOML loading for the
    # new sub-blocks. Until then, pydantic defaults are authoritative.
    agent_config: AgentConfig = Field(default_factory=AgentConfig)
    # MT-02 + MT-03: GoTrue magic-link auth + bootstrap admin email +
    # frontend origin handles. Env-only — no TOML surface.
    # ``HIREEX_AUTH__JWT_SECRET`` / ``HIREEX_AUTH__GOTRUE_URL`` /
    # ``HIREEX_AUTH__DEFAULT_USER`` / ``HIREEX_WEB__PUBLIC_ORIGIN`` etc.
    auth: AuthSettings = Field(default_factory=AuthSettings)
    web: WebSettings = Field(default_factory=WebSettings)
    # MT-09: billing — provider-agnostic surface, off by default
    # (``HIREEX_BILLING__PROVIDER=none``). With Lemon Squeezy the
    # ``LEMONSQUEEZY_*`` env vars come from the operator's own store.
    billing: BillingSettings = Field(default_factory=BillingSettings)
    # MT-19: preflight gate + ultra-admin allowlist + Resend REST.
    admin: AdminSettings = Field(default_factory=AdminSettings)
    resend: ResendSettings = Field(default_factory=ResendSettings)
    # MT-17: typed surfaces replacing bare ``os.getenv`` in scripts/.
    bench: BenchSettings = Field(default_factory=BenchSettings)
    local_db: LocalDbSettings = Field(default_factory=LocalDbSettings)
    # MT-191..199: observability surface (Sentry DSN, on-call email,
    # admin-audit retention knob, ...).
    observability: ObservabilitySettings = Field(
        default_factory=ObservabilitySettings,
    )


class SearchQuery(BaseSettings):
    """Search query configuration."""

    keywords: str
    location: str | None = None


class SearchLadder(BaseSettings):
    """Single query ladder — semantically-related titles grouped together.

    Sampling:
        - ``"all"``: emit every keyword on each cycle (high coverage).
        - ``"round_robin"``: the caller picks one keyword per cycle.

    The flat ``search_queries`` list on :class:`SearchQueriesSettings` is
    the derived, post-sampling flattening used by legacy callers.
    """

    sampling: str = "all"
    location: str | None = None
    keywords: list[str] = []


class SearchLocations(BaseSettings):
    """Source-neutral geographic fan-out (``[search.locations]``).

    The ingest CLI cross-products every configured query with each
    entry in ``primary`` so one keyword run covers several regions.
    Adapters receive the entry as a plain ``location`` string; the
    ATS-direct and remote-feed adapters ignore it and location
    filtering happens downstream in the prefilter / scorer.
    """

    primary: list[str] = [
        "Remote",
        "European Union",
        "United Kingdom",
        "Germany",
        "Netherlands",
        "France",
        "Spain",
    ]


class SearchSection(BaseSettings):
    """Container for the top-level ``[search]`` table in the TOML.

    Unknown sub-tables are ignored so an older ``search_queries.toml``
    that still carries provider-specific tables keeps loading.
    """

    locations: SearchLocations = Field(default_factory=SearchLocations)

    model_config = SettingsConfigDict(extra="ignore")


class SearchQueriesSettings(BaseSettings):
    """Search queries configuration (ladders + defaults + flat list)."""

    search_queries: list[SearchQuery] = []
    ladders: dict[str, SearchLadder] = {}
    search: SearchSection = Field(default_factory=SearchSection)


class CandidateProfile(BaseSettings):
    """Candidate profile configuration."""

    # All sections from TOML as dictionaries - preserve everything
    candidateProfile: dict = {}
    preferences: dict = {}
    core: dict = {}
    secondary: dict = {}
    exploratory: dict = {}
    transferable_skills: dict = {}
    management: dict = {}
    hard_no: dict = {}
    weights: dict = {}
    personality: dict = {}
    skill_levels: dict = {}
    experience_history: dict = {}
    education_certs: dict = {}
    psych_traits: dict = {}
    filters: dict = {}
    constraints: dict = {}
    avoid_stack: dict = {}
    domain_focus: dict = {}

    # Legacy fields for backward compatibility
    profile: dict = {}
    skills: dict = {}
    experience: dict = {}
    flags: dict = {}
    deal_breakers: dict = {}

    model_config = SettingsConfigDict(extra="allow")


def _load_toml(path: Path) -> dict:
    """Load TOML configuration file.

    Args:
        path: Filesystem path to the TOML file. Accepts ``Path`` or any
            object that ``Path()`` can wrap (kept permissive so legacy
            string callers keep working).

    Returns:
        Parsed TOML payload, or an empty dict when the file is absent.
    """
    p = Path(path)
    if not p.exists():
        return {}
    with p.open("rb") as f:
        return tomli.load(f)


def _check_env_overrides() -> None:
    """Check for and warn about non-secret env overrides that will be ignored."""
    global _warned_env_overrides

    if _warned_env_overrides:
        return

    # Check for non-secret env overrides that should be in settings.toml
    banned_env_vars = [
        "HIREEX_SCORING__BATCH_SIZE",
        "HIREEX_SCORING__CONCURRENT_REQUESTS",
        "HIREEX_LLM__MODEL",
        "HIREEX_LLM__BASE_URL",
        "HIREEX_LLM__TEMPERATURE",
        "HIREEX_LLM__MAX_TOKENS",
    ]

    found_overrides = [var for var in banned_env_vars if os.getenv(var)]

    if found_overrides:
        logger.warning(
            "Env overrides for non-secret settings detected but ignored. "
            "Move these to settings.toml: %s",
            ", ".join(found_overrides),
        )
        _warned_env_overrides = True


def _apply_toml_settings(settings: Settings, toml_cfg: dict) -> None:
    """Apply TOML settings to the settings object."""

    # Database settings (non-secrets only)
    if "database" in toml_cfg:
        db_cfg = toml_cfg["database"]
        settings.database.pool_size = db_cfg.get(
            "pool_size", settings.database.pool_size
        )
        settings.database.max_overflow = db_cfg.get(
            "max_overflow", settings.database.max_overflow
        )
        settings.database.echo = db_cfg.get("echo", settings.database.echo)
        # MT-24: maintenance_url (app_admin role) — DSN secret-grade,
        # but TOML overrides allowed for dev parity with the runtime URL.
        if "maintenance_url" in db_cfg:
            settings.database.maintenance_url = db_cfg["maintenance_url"]

    # LLM settings (non-secrets only)
    if "llm" in toml_cfg:
        llm_cfg = toml_cfg["llm"]

        # Apply non-secret LLM settings from TOML
        for key in [
            "mode",
            "local_base_url",
            "local_model",
            "base_url",
            "model",
            "temperature",
            "max_tokens",
            "openrouter_provider",
        ]:
            if key in llm_cfg:
                setattr(settings.llm, key, llm_cfg[key])

        # Handle provider routing object
        if "provider" in llm_cfg:
            settings.llm.provider = llm_cfg["provider"]
        elif (
            settings.llm.provider is None
            and settings.llm.openrouter_provider is not None
            and str(settings.llm.openrouter_provider).strip()
        ):
            # Map legacy openrouter_provider to provider.order
            settings.llm.provider = {
                "order": [str(settings.llm.openrouter_provider).strip()],
            }

        # Normalize base_url for OpenAI-compatible endpoints
        try:
            base = str(settings.llm.base_url).strip()
            parsed = urlparse(base)
            if parsed.scheme and parsed.netloc:
                path_no_slash = parsed.path.rstrip("/")
                if not path_no_slash.endswith("/v1"):
                    settings.llm.base_url = base.rstrip("/") + "/v1"
        except Exception as exc:
            logger.debug("LLM base_url normalization skipped: %s", exc)

    # Prefilter settings
    if "prefilter" in toml_cfg:
        prefilter_cfg = toml_cfg["prefilter"]
        for key in [
            "enabled",
            "threshold",
            "use_stoplist",
            "stoplist_path",
            "timeout",
            "concurrent",
            "mode",
            "local_base_url",
            "local_model",
            "base_url",
            "model",
            "fallback_model",
            "temperature",
            "max_tokens",
        ]:
            if key in prefilter_cfg:
                setattr(settings.prefilter, key, prefilter_cfg[key])

    # Filters settings (pre-LLM gate knobs)
    if "filters" in toml_cfg:
        filters_cfg = toml_cfg["filters"]
        for key in ["fuzz_threshold"]:
            if key in filters_cfg:
                setattr(settings.filters, key, filters_cfg[key])

    # Agent settings (ticket A-02: LLM fallback chain)
    if "agent" in toml_cfg:
        agent_cfg = toml_cfg["agent"]
        if "llm" in agent_cfg:
            llm_cfg = agent_cfg["llm"]
            if "fallback_chain" in llm_cfg:
                chain = llm_cfg["fallback_chain"]
                if not isinstance(chain, list) or not all(
                    isinstance(m, str) and m for m in chain
                ):
                    raise ValueError(
                        "[agent.llm].fallback_chain must be a non-empty list[str]",
                    )
                settings.agent.llm.fallback_chain = list(chain)

    # Ingestion settings
    if "ingestion" in toml_cfg:
        ingestion_cfg = toml_cfg["ingestion"]
        # Include concurrency knobs to make runtime tuning easier
        for key in [
            "batch_size",
            "max_retries",
            "retry_delay",
            "sources",
            "min_batch_delay",
            "max_batch_delay",
            "default_limit",
            "fetch_batch_size",
            "process_concurrency",
        ]:
            if key in ingestion_cfg:
                setattr(settings.ingestion, key, ingestion_cfg[key])

    # Scoring settings (authoritative from TOML)
    if "scoring" in toml_cfg:
        scoring_cfg = toml_cfg["scoring"]
        for key in [
            "batch_size",
            "concurrent_requests",
            "timeout",
            "min_description_length",
        ]:
            if key in scoring_cfg:
                setattr(settings.scoring, key, scoring_cfg[key])

    # API settings
    if "api" in toml_cfg:
        api_cfg = toml_cfg["api"]
        for key in ["host", "port", "debug"]:
            if key in api_cfg:
                setattr(settings.api, key, api_cfg[key])

    # Keys settings
    if "keys" in toml_cfg:
        keys_cfg = toml_cfg["keys"]
        for key in ["source", "json_path"]:
            if key in keys_cfg:
                setattr(settings.keys, key, keys_cfg[key])


def _post_load_validation(settings: Settings) -> None:
    """Perform post-load validation and normalization."""

    # Handle API key fallback. ``settings.llm.openai_api_key`` is now a
    # typed field (MT-17 — reads bare ``OPENAI_API_KEY`` or
    # ``HIREEX_LLM__OPENAI_API_KEY``), so ``os.getenv`` here is no longer
    # needed. Keep the fallback semantics: any non-empty OpenAI key is
    # used to seed ``llm.api_key`` when the latter is unset.
    if not settings.llm.api_key and settings.llm.openai_api_key:
        settings.llm.api_key = settings.llm.openai_api_key

    # Transition window: if the new OPENROUTER_API_KEY was not set but the
    # legacy HIREEX_LLM__API_KEY is populated, use the latter as a fallback
    # so existing installs keep working across the T220 cutover.
    if not settings.openrouter.api_key and settings.llm.api_key:
        logger.warning(
            "OPENROUTER_API_KEY is empty; falling back to HIREEX_LLM__API_KEY "
            "(deprecated; will be removed in a follow-up ticket).",
        )
        settings.openrouter.api_key = settings.llm.api_key


# ---------------------------------------------------------------------------
# MT-03: per-user config loaders.
#
# The three legacy ``@lru_cache`` singletons (``get_settings``,
# ``get_search_queries``, ``get_candidate_profile``) are replaced by per-user
# loaders keyed on ``user_id`` (the email). Caching moves to
# ``cachetools.TTLCache`` with a 60 s TTL so MT-06's profile editor surfaces
# without a process restart. The original three names survive as deprecated
# thin wrappers that resolve ``Settings.auth.default_user`` and emit a
# ``DeprecationWarning``; MT-04 deletes them once every flow signature carries
# ``user_id`` explicitly.
# ---------------------------------------------------------------------------

_USER_SLUG_RE = re.compile(r"[^A-Za-z0-9@._+\-]")
_PATH_TRAVERSAL_TOKENS = ("..", "/", "\\")


# 256 active users per process is enough for v1 (single API container on the
# VPS); revisit when MT-08/09 admit paying users beyond that headcount.
#
# TTLCache defaults to ``time.monotonic`` which ``freezegun`` does not patch.
# We wrap ``time.time`` in a lambda so the lookup happens per-call, which lets
# freezegun's monkey-patched wall clock drive expiry deterministically. NTP
# clock-skew that would matter is far larger than 60 s anyway, so wall-clock
# is correct here.
def _wallclock() -> float:
    """Re-resolved wall clock so ``freezegun`` can patch it in unit tests."""
    return time.time()


_PROFILE_CACHE: TTLCache = TTLCache(maxsize=256, ttl=60, timer=_wallclock)
_QUERIES_CACHE: TTLCache = TTLCache(maxsize=256, ttl=60, timer=_wallclock)
_SETTINGS_CACHE: TTLCache = TTLCache(maxsize=256, ttl=60, timer=_wallclock)
# Tracks ``(user_id, surface)`` pairs we have already logged a fallback warning
# for so the log doesn't spam on every load. Cleared whenever a TTL cache is
# cleared in tests (see ``_clear_user_caches``).
_FALLBACK_LOGGED: set[tuple[str, str]] = set()


def _slugify_user(user_id: str) -> str:
    """Normalize an email-like user id into a safe filename component.

    Args:
        user_id: Raw user identifier (typically an email address).

    Returns:
        Filename-safe slug. Email-friendly characters
        (``@``, ``.``, ``+``, ``-``, ``_``) survive untouched, so
        an email-shaped id maps directly to ``<id>.toml``. Any
        path-traversal punctuation (``/``, ``\\``, etc.) collapses to
        underscores.
    """
    return _USER_SLUG_RE.sub("_", user_id.strip())


def _slugify_user_email(email: str) -> str:
    """Strict slugifier for per-user TOML lookups (MT-03).

    Args:
        email: Raw user email. Whitespace is stripped and the result is
            lowercased so case-different variants of the same address
            don't fork the cache.

    Returns:
        Filename-safe slug containing only ``[A-Za-z0-9@._+-]`` plus the
        original ``@`` / ``.`` punctuation.

    Raises:
        ValueError: If the input is empty after stripping, contains
            path-traversal punctuation (``..``, ``/``, ``\\``), or
            contains characters outside the allowed alphabet. Callers
            must catch and fall back to the admin user.
    """
    if not isinstance(email, str):
        raise ValueError("user_id must be a string")
    cleaned = email.strip().lower()
    if not cleaned:
        raise ValueError("user_id is empty after strip")
    for token in _PATH_TRAVERSAL_TOKENS:
        if token in cleaned:
            raise ValueError(f"user_id contains forbidden token {token!r}")
    if _USER_SLUG_RE.search(cleaned):
        raise ValueError(f"user_id contains forbidden characters: {email!r}")
    return cleaned


def _config_dir() -> Path:
    """Return the repo-rooted ``config/`` directory."""
    return Path(__file__).resolve().parent.parent / "config"


def _default_user_id() -> str:
    """Resolve the bootstrap user id (admin email).

    Used by the deprecated wrappers and by call sites that legitimately
    have no user context (Alembic env, db-engine warm-up). Reads
    ``HIREEX_AUTH__DEFAULT_USER`` via :class:`AuthSettings`, defaulting
    to the ``admin@example.com`` placeholder.
    """
    return AuthSettings().default_user


def _resolve_user_slug(user_id: str) -> str:
    """Return a strict slug, falling back to the admin slug on bad input.

    Logged once per offending ``user_id`` so the warning stream surfaces
    every bad caller during MT-04 rollout without spamming on hot paths.
    """
    try:
        return _slugify_user_email(user_id)
    except ValueError:
        admin = _default_user_id()
        key = (user_id if isinstance(user_id, str) else repr(user_id), "slug")
        if key not in _FALLBACK_LOGGED:
            logger.warning(
                "user_id=%r failed slugification — falling back to admin %r",
                user_id,
                admin,
            )
            _FALLBACK_LOGGED.add(key)
        return _slugify_user_email(admin)


def _log_fallback_once(user_id: str, surface: str) -> None:
    """Emit a warning the first time per ``(user_id, surface)`` pair."""
    key = (user_id, surface)
    if key in _FALLBACK_LOGGED:
        return
    _FALLBACK_LOGGED.add(key)
    logger.warning(
        "user_config_fallback user_id=%s surface=%s — using global TOML",
        user_id,
        surface,
    )


def _resolve_user_toml(
    user_id: str,
    user_dir: Path,
    global_path: Path,
    surface: str,
) -> dict:
    """Resolve the TOML payload for ``user_id`` with global fallback.

    Args:
        user_id: Original (un-slugified) user id; used for fallback log
            keying and strict-mode error messages.
        user_dir: Directory holding per-user TOMLs (created on demand).
        global_path: Legacy global TOML used as the fallback.
        surface: Short label (``"profile"`` / ``"queries"`` / ``"settings"``)
            included in the fallback warning.

    Returns:
        Parsed TOML payload. Empty when neither file exists and
        ``strict_user_config`` is off.

    Raises:
        FileNotFoundError: If the per-user file is missing and
            ``Settings.auth.strict_user_config`` is true.
    """
    slug = _resolve_user_slug(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    user_path = user_dir / f"{slug}.toml"
    if user_path.exists():
        return _load_toml(user_path)
    if AuthSettings().strict_user_config:
        raise FileNotFoundError(
            f"Strict user-config mode: missing {user_path} for user {user_id!r}",
        )
    _log_fallback_once(user_id, surface)
    return _load_toml(global_path)


def get_candidate_profile_for_user(user_id: str) -> CandidateProfile:
    """Return the ``CandidateProfile`` for ``user_id`` (60 s TTL cache).

    Reads ``config/profiles/{slug}.toml`` and falls back to
    ``config/candidate_profile.toml`` when the per-user file is absent.
    Cache invalidation is automatic after 60 s so edits via MT-06
    surface promptly without a process restart.
    """
    if user_id in _PROFILE_CACHE:
        return _PROFILE_CACHE[user_id]
    cfg_dir = _config_dir()
    data = _resolve_user_toml(
        user_id,
        user_dir=cfg_dir / "profiles",
        global_path=cfg_dir / "candidate_profile.toml",
        surface="profile",
    )
    profile = CandidateProfile(**data)
    _PROFILE_CACHE[user_id] = profile
    return profile


def get_search_queries_for_user(user_id: str) -> SearchQueriesSettings:
    """Return the :class:`SearchQueriesSettings` for ``user_id`` (60 s TTL).

    Reads ``config/queries/{slug}.toml`` and falls back to
    ``config/search_queries.toml`` when the per-user file is absent.
    """
    if user_id in _QUERIES_CACHE:
        return _QUERIES_CACHE[user_id]
    cfg_dir = _config_dir()
    data = _resolve_user_toml(
        user_id,
        user_dir=cfg_dir / "queries",
        global_path=cfg_dir / "search_queries.toml",
        surface="queries",
    )
    queries = SearchQueriesSettings(**data)
    _QUERIES_CACHE[user_id] = queries
    return queries


def get_settings_for_user(user_id: str) -> Settings:
    """Return the :class:`Settings` object for ``user_id`` (60 s TTL).

    Reads ``config/user_settings/{slug}.toml`` and falls back to
    ``config/settings.toml`` when the per-user file is absent. Secrets
    still come from ``.env`` via :func:`dotenv.load_dotenv`; the TOML
    only carries non-secret overrides (model ids, batch sizes, etc.).
    """
    if user_id in _SETTINGS_CACHE:
        return _SETTINGS_CACHE[user_id]

    from dotenv import load_dotenv

    load_dotenv()
    _check_env_overrides()

    settings = Settings()

    cfg_dir = _config_dir()
    user_dir = cfg_dir / "user_settings"
    global_path = cfg_dir / "settings.toml"

    user_dir.mkdir(parents=True, exist_ok=True)
    slug = _resolve_user_slug(user_id)
    user_path = user_dir / f"{slug}.toml"

    if user_path.exists():
        toml_cfg = _load_toml(user_path)
    elif AuthSettings().strict_user_config:
        raise FileNotFoundError(
            f"Strict user-config mode: missing {user_path} for user {user_id!r}",
        )
    else:
        _log_fallback_once(user_id, "settings")
        toml_cfg = _load_toml(global_path)

    if toml_cfg:
        _apply_toml_settings(settings, toml_cfg)

    _post_load_validation(settings)
    _SETTINGS_CACHE[user_id] = settings
    return settings


def _clear_user_caches() -> None:
    """Drop every per-user cache entry. Test-only seam."""
    _PROFILE_CACHE.clear()
    _QUERIES_CACHE.clear()
    _SETTINGS_CACHE.clear()
    _FALLBACK_LOGGED.clear()


def get_settings() -> Settings:
    """Deprecated process-global wrapper around :func:`get_settings_for_user`.

    Returns the admin user's :class:`Settings`. MT-04 deletes this shim
    once every flow signature threads ``user_id`` explicitly.
    """
    warnings.warn(
        "get_settings() is deprecated; use get_settings_for_user(user_id). "
        "Removed in MT-04.",
        DeprecationWarning,
        stacklevel=2,
    )
    return get_settings_for_user(_default_user_id())


def get_search_queries() -> SearchQueriesSettings:
    """Deprecated wrapper. Use :func:`get_search_queries_for_user`."""
    warnings.warn(
        "get_search_queries() is deprecated; use "
        "get_search_queries_for_user(user_id). Removed in MT-04.",
        DeprecationWarning,
        stacklevel=2,
    )
    return get_search_queries_for_user(_default_user_id())


def get_candidate_profile() -> CandidateProfile:
    """Deprecated wrapper. Use :func:`get_candidate_profile_for_user`."""
    warnings.warn(
        "get_candidate_profile() is deprecated; use "
        "get_candidate_profile_for_user(user_id). Removed in MT-04.",
        DeprecationWarning,
        stacklevel=2,
    )
    return get_candidate_profile_for_user(_default_user_id())
