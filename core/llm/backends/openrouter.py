"""OpenRouter scoring backend.

Direct ``httpx`` client against OpenRouter's OpenAI-compatible
``/chat/completions`` endpoint. One retry layer (tenacity); provider
fallback is handled by OpenRouter itself. Model-level fallback
(default -> secondary) kicks in on 5xx, transport errors, or pydantic
validation failures.

Billing cap: ``stop_after_attempt(2)`` on BOTH primary and fallback
paths bounds the worst-case billable calls at 2 x 2 = 4 per logical
request (was 6 with 3x3). This is an explicit availability-vs-cost
trade-off — on a flaky upstream we absorb one extra failure before
giving up, rather than amplifying paid-model spend 6x.

See ADR-004 for the model-not-provider fallback decision.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import contextlib
import contextvars
from hashlib import sha256
import logging
import time
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError
import structlog
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from core.config import Settings
from core.settings_store import load_user_settings

log = logging.getLogger(__name__)
slog = structlog.get_logger(__name__)

M = TypeVar("M", bound=BaseModel)

# MT-892: per-asyncio-task last-call metadata. Populated by
# :meth:`OpenRouterBackend._call` / ``_call_text`` after a successful
# OR HTTP-200, read by :meth:`OpenRouterBackend.pop_last_call_meta`
# from the calling task's billing closure.
#
# The shape is ``(prompt_tokens, completion_tokens, generation_id)``;
# ``None`` for any field the OR response did not carry. We use a
# ``ContextVar`` (not an instance attribute) because the scoring
# worker shares one ``OpenRouterBackend`` across an
# ``asyncio.gather(_score_one for _ in jobs)`` semaphore-bounded fan-
# out — concurrent ``_call`` invocations on the same backend would
# otherwise clobber each other's meta. ``ContextVar`` is per-Task by
# asyncio's contract, so each ``_score_one`` task sees only its own
# call's id even at concurrency 5+.
#
# The default ``(None, None, None)`` is the "no data captured yet"
# sentinel — :func:`core.scoring.with_quote.score_and_persist_with_wallet`
# treats a ``gen_id is None`` payload as "fall back to the catalog
# rack rate", which is the pre-MT-892 behaviour. So callers that do
# not invoke ``pop_last_call_meta`` keep their existing semantics.
_LastCallMeta = tuple[int | None, int | None, str | None]
_last_call_meta_var: contextvars.ContextVar[_LastCallMeta] = contextvars.ContextVar(
    "openrouter_last_call_meta",
    default=(None, None, None),
)

# MT-885: 60-second TTL cache for the BYOK plan lookup.  The lookup sits on
# the hot path (backend __init__); caching avoids a raw DB round-trip on
# every scoring call while still catching subscription changes within one
# minute.  Dict entries are ``(plan_slug, monotonic_timestamp)``.
_BYOK_PLAN_CACHE: dict[str, tuple[str, float]] = {}
_BYOK_PLAN_TTL: float = 60.0


class OpenRouterPayloadError(Exception):
    """HTTP-200 but the body is malformed or carries an ``error`` field.

    OpenRouter (and the upstream providers it proxies) sometimes returns
    200 with ``{"error": {...}}`` instead of the expected
    ``{"choices": [...]}`` when the chosen model is rate-limited,
    temporarily unavailable, or returns empty content. Surfacing that
    case as ``KeyError: 'choices'`` buried the root cause; now we raise
    this dedicated retryable exception with the provider's own message.
    """


class BYOKNotAllowed(Exception):
    """Raised when a non-Pro user has pasted a BYOK key into /settings.

    MT-83: BYOK is a Pro-only affordance. Free / Plus users who paste
    their own OpenRouter key bypass the per-user sub-key + L4 cap and
    can hit paid models on their own quota — wallet bookkeeping never
    decrements because OR sees a different bearer token. This exception
    fires at backend init so the breach never reaches a wire call.
    """


def _user_plan_for_byok(user_id: Any | None) -> str:
    """Best-effort sync lookup of the user's effective plan for BYOK gating.

    MT-83 helper.  Returns ``"free"`` on any error (fail-closed).

    MT-885: expands the SELECT to include staleness columns so a Pro row
    whose webhook hasn't fired yet is still treated as Free.  Conditions
    that force ``"free"`` regardless of ``users.plan``:

    * ``deleted_at IS NOT NULL`` — account deleted.
    * ``billing_subscription_id IS NULL`` — sub cancelled or expired.
    * ``plan_renews_at < now()`` — renewal window has passed.
    * ``payment_grace_until < now()`` — grace period expired.

    Result is cached for :data:`_BYOK_PLAN_TTL` seconds per ``user_id``
    to avoid a raw DB hit on every scoring-call backend init.
    """
    if user_id is None:
        return "free"
    uid_str = str(user_id)
    cached = _BYOK_PLAN_CACHE.get(uid_str)
    if cached is not None and time.monotonic() - cached[1] < _BYOK_PLAN_TTL:
        return cached[0]
    try:
        from datetime import UTC as _UTC, datetime as _dt

        from sqlalchemy import text as _text

        from core.db.engine import get_session
        from core.settings_store import _run_async

        async def _fetch_plan() -> str:
            async with get_session() as sess:
                row = (
                    await sess.execute(
                        _text(
                            "SELECT plan, plan_renews_at, payment_grace_until, "
                            "       deleted_at, billing_subscription_id "
                            "  FROM users WHERE id = CAST(:uid AS uuid)",
                        ),
                        {"uid": uid_str},
                    )
                ).first()
            if row is None:
                return "free"
            plan = str(row[0] or "free").lower()
            if plan != "pro":
                return plan
            # MT-885: validate Pro is still live; stale-webhook window must
            # fail closed rather than letting BYOK slip through.
            now = _dt.now(_UTC)
            plan_renews_at, payment_grace_until, deleted_at, sub_id = (
                row[1],
                row[2],
                row[3],
                row[4],
            )
            if deleted_at is not None:
                return "free"
            if sub_id is None:
                return "free"
            if plan_renews_at is not None and plan_renews_at < now:
                return "free"
            if payment_grace_until is not None and payment_grace_until < now:
                return "free"
            return plan

        result = str(_run_async(_fetch_plan))
    except Exception:
        log.error(
            "openrouter.byok_plan_lookup_failed user_id=%s",
            user_id,
            exc_info=True,
        )
        # MT-911: fail closed (raise) instead of silently returning "free".
        raise
    # MT-885/890: 60s TTL cache so we don't hit the DB on every BYOK call.
    _BYOK_PLAN_CACHE[uid_str] = (result, time.monotonic())
    return result


class AllTiersExhausted(Exception):
    """Raised by ``OpenRouterBackend.complete_chain`` when every tier fails.

    Carries the per-tier attempt log so the caller (A-07 boot probe, A-08
    agent probes) can write a single ``agent_audit_entries`` row with the
    full trail.

    Attributes:
        attempts: list of ``(tier_index, model, last_exception)`` triples
                  in the order the chain was walked.
    """

    def __init__(
        self,
        attempts: list[tuple[int, str, BaseException]],
    ) -> None:
        self.attempts = attempts
        msg = "; ".join(
            f"[{i}] {model}: {exc.__class__.__name__}" for i, model, exc in attempts
        )
        super().__init__(f"all LLM tiers exhausted: {msg}")


# MT-125 + MT-128 + MT-159: retry only the exceptions that did NOT cost
# us money. Transport errors never reached the model; 5xx is "OR/upstream
# blew up" and is typically un-billed; 4xx (rate-limit, validation),
# ``OpenRouterPayloadError`` (HTTP-200 + broken body — the model already
# burnt tokens), and ``ValidationError`` (cached body or fresh body that
# does not match the current schema) are deterministic for the (model,
# prompt) pair and retrying same-tier just doubles the spend with no
# better outcome. Surface the failure to the tier walker; the next tier
# may answer cleanly.
_TRANSIENT_TRANSPORT: tuple[type[BaseException], ...] = (httpx.TransportError,)


def _is_retryable(exc: BaseException) -> bool:
    """Return True iff the exception is safe to retry on the same tier."""
    if isinstance(exc, _TRANSIENT_TRANSPORT):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            code = int(exc.response.status_code)
        except Exception:
            return False
        return 500 <= code < 600
    return False


# Tier-walk fall-through set: any of these means "this tier failed; go
# to the next tier without retrying same-model". Includes the retryable
# transport errors so a transient blip propagates after the local retry
# budget is exhausted.
_RETRYABLE: tuple[type[BaseException], ...] = (
    httpx.HTTPStatusError,
    httpx.TransportError,
    ValidationError,
    OpenRouterPayloadError,
)


# MT-128: per-process cache of ``id(response_model)`` -> 8-char schema
# hash. ``model_json_schema()`` walks the dict graph; cache once per
# class so the hot path is one dict lookup. The hash flips whenever an
# axis is added / removed / renamed / re-bounded; cached LLM bodies
# produced under the previous shape no longer collide with the new
# request and short-circuit to a paid call exactly once.
_SCHEMA_HASH_CACHE: dict[int, str] = {}


def _schema_hash(response_model: type[BaseModel]) -> str:
    """Return a stable 8-char hash of ``response_model``'s pydantic schema."""
    cls_id = id(response_model)
    cached = _SCHEMA_HASH_CACHE.get(cls_id)
    if cached is not None:
        return cached
    try:
        import json as _json

        body = _json.dumps(
            response_model.model_json_schema(),
            sort_keys=True,
        ).encode("utf-8")
    except Exception:
        body = response_model.__qualname__.encode("utf-8")
    digest = sha256(body).hexdigest()[:8]
    _SCHEMA_HASH_CACHE[cls_id] = digest
    return digest


def _resolve_chain_budget_cents() -> int:
    """Sonar S4144 dedup helper — read the per-logical-request OR cap from
    settings (or fall back to 5¢, ~one Sonnet call). Used by both
    :meth:`OpenRouterBackend.complete_chain` and ``complete_text_chain``.
    """
    # Lazy import keeps the LLM module's hot import graph lean — the
    # billing/config surface is only consumed by the budget cap.
    from core.config import get_settings as _gs

    return int(
        getattr(_gs().openrouter, "fallback_chain_max_billable_cents", 5) or 5,
    )


# MT-894: agent fallback chain slugs that ship as defaults in
# :class:`core.config.AgentLLMSettings` but are deliberately NOT in
# :data:`core.billing.pricing.CATALOG` (the catalog is the SSOT for the
# *paid* surface; expanding it with free-pool curation would couple the
# probes to wallet-side drift tests). Mapping these slugs explicitly here
# gives the chain budget walker a real ``tier_rack=0`` AND keeps the
# audit hook from logging an ``unknown_model`` warning that the cost
# canary cannot reconcile.
#
# An entry here is a *promise*: this slug is part of the OR free pool
# (``:free`` suffix, no master-key billing). If a future agent chain
# default needs paid coverage, it MUST be added to ``CATALOG`` first.
_AGENT_FREE_FALLBACK_SLUGS: frozenset[str] = frozenset({
    "openai/gpt-oss-120b:free",
    "openai/gpt-oss-20b:free",
    "inclusionai/ling-2.6-flash:free",
    "inclusionai/ling-2.6-1t:free",
    "tencent/hy3-preview:free",
    "nvidia/nemotron-3-super-120b-a12b:free",
    "nvidia/nemotron-3-nano-30b-a3b:free",
    "z-ai/glm-4.5-air:free",
    "minimax/minimax-m2.5:free",
})


def _tier_rack_cents(model: str) -> float:
    """Look up the catalog rack rate for a tier (used by the budget cap).

    MT-894: pre-fix this returned ``0.0`` on any catalog miss — a paid
    BYOK-only ``:free`` slug or a typo in the agent chain looked free
    on paper, the budget cap (5¢) became meaningless, and the master
    key burned silently. The new policy:

    * Catalog hit: return the row's ``rack_cents_per_call``.
    * Catalog miss + slug in :data:`_AGENT_FREE_FALLBACK_SLUGS`: ``0.0``
      (we own this slug; it is genuinely free).
    * Catalog miss + ``:free`` suffix but NOT on the allow-list: log a
      structured ``unknown_free_slug`` warning and return ``0.0`` so a
      typo is visible without breaking the chain walker.
    * Catalog miss + non-``:free`` suffix: return a conservative
      ``inf``-like value (the chain budget cap itself) so the walker
      bails before billing. Loud structured warning so the operator
      sees the regression in flight.
    """
    from core.billing.pricing import PricingError, get_entry

    try:
        return float(get_entry(model).rack_cents_per_call)
    except PricingError:
        if model in _AGENT_FREE_FALLBACK_SLUGS:
            return 0.0
        if model.endswith(":free"):
            slog.warning(
                "openrouter.unknown_free_slug",
                model=model,
                note="slug not in CATALOG and not on agent free fallback list — "
                "treated as free; add to _AGENT_FREE_FALLBACK_SLUGS or CATALOG.",
            )
            return 0.0
        # Non-free slug not in CATALOG: return a value that always trips
        # the chain budget cap so the walker refuses to bill. The cap
        # itself is read at call sites; this constant is "the largest
        # plausible cap". Plus log loudly.
        slog.warning(
            "openrouter.unknown_paid_slug",
            model=model,
            note="non-free slug not in CATALOG — refusing to bill; "
            "add to CATALOG or remove from chain.",
        )
        return 1e9


def _capture_last_call_meta(body: Any, usage: Any) -> None:
    """Sonar S4144 dedup helper — split id + per-call token shape into the
    per-Task ``_last_call_meta_var`` so :meth:`OpenRouterBackend._call` /
    :meth:`OpenRouterBackend._call_text` no longer carry identical capture
    blocks. See the module-level ``_last_call_meta_var`` docstring for why
    we use a ``ContextVar`` rather than an instance attribute.
    """
    gen_id = (
        body.get("id")
        if isinstance(body, dict) and isinstance(body.get("id"), str)
        else None
    )
    pt: int | None = None
    ct: int | None = None
    if isinstance(usage, dict):
        with contextlib.suppress(TypeError, ValueError):
            _pt_raw = int(usage.get("prompt_tokens") or 0)
            pt = _pt_raw if _pt_raw > 0 else None
        with contextlib.suppress(TypeError, ValueError):
            _ct_raw = int(usage.get("completion_tokens") or 0)
            ct = _ct_raw if _ct_raw > 0 else None
    _last_call_meta_var.set((pt, ct, gen_id))


def _build_cache_key(
    model: str,
    prompt: str,
    response_model: type[BaseModel],
    *,
    temperature: float = 0.1,
    response_format: str = "json_object",
) -> str:
    """Build the LLM-response cache key including schema + sampling shape.

    MT-128: the legacy key was ``sha256(f"{model}|{prompt}")[:32]``. A
    new axis on ``JobScore`` did not invalidate cached bodies, so the
    next call hit the cache, ``model_validate_json`` failed, the retry
    path burnt a paid call, and the proc metrics looked like the model
    was flaking. Folding the schema hash + sampling params into the key
    eliminates that footgun.
    """
    payload = (
        f"{model}|t={temperature}|fmt={response_format}|"
        f"sch={_schema_hash(response_model)}|{prompt}"
    )
    return "llm:resp:" + sha256(payload.encode("utf-8")).hexdigest()[:32]


# MT-898: per-process dedup so the "default model is paid for a plan
# that can't afford it" warning emits once per (slug, plan) combo.
_DEFAULT_MODEL_PAID_WARNED: set[tuple[str, str]] = set()

# MT-898: per-instance bearer-refresh TTL. 30s is short enough that a
# revoked BYOK key clears within half a minute on long-lived flows but
# long enough that the per-call DB round-trip stays out of the hot path.
_BYOK_BEARER_TTL_S: float = 30.0


class OpenRouterBackend:
    """OpenRouter-backed ``ScoringBackend`` with model-level fallback."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
        model_default: str | None = None,
        model_fallback: str | None = None,
        base_url: str | None = None,
        ordered_chain: Sequence[str] | None = None,
        user_id: Any | None = None,
    ) -> None:
        # T-505: per-call stats counters accumulated since the last
        # ``pop_call_stats`` — callers (scoring worker) poll these after
        # every ``complete`` to attribute tokens / retries / cache hits
        # without the backend needing to know about the Redis metrics
        # surface directly. All writes happen on the event loop, so no
        # lock is required; pop-and-reset is a two-read sequence that
        # tolerates occasional under-reporting at a concurrent tick.
        self._stats_tokens: int = 0
        self._stats_retries: int = 0
        self._stats_cache_hits: int = 0
        # MT-159: hold the actor id so the failed-tier audit row can be
        # attributed to the right tenant (cost canary keys on user_id).
        self._user_id: Any | None = user_id
        # MT-898: keep the master OR API key for the fallback path AND
        # for refreshes when a BYOK key gets revoked / swapped. The bearer
        # is resolved per-call (not baked into ``self._client.headers``)
        # so revocation / rotation propagates within ``_BYOK_BEARER_TTL_S``
        # instead of the flow lifetime (which can be hours / unbounded
        # for daemon-mode scoring).
        self._master_api_key: str = ""
        self._bearer_cached: str = ""
        self._bearer_cached_at: float = 0.0
        self._bearer_kind_cached: str = "master"  # "master" | "byok"
        s = settings.openrouter

        # MT-90: prefer the actor's user_settings row (MT-50). Zero-arg
        # ``load_user_settings()`` falls back to admin defaults and is
        # only used by daemons / boot probes that cannot thread a real
        # actor. Routes always pass ``user_id`` so wallet attribution
        # lands on the right tenant. MT-111: emit a structured warning on
        # zero-arg construction so unscoped sites are grep-able.
        try:
            if user_id is None:
                slog.warning(
                    "openrouter.user_id_missing",
                    note="OpenRouterBackend constructed without user_id; "
                    "falling back to admin defaults — multi-tenant calls "
                    "must thread the resolved actor (MT-111).",
                )
                user = load_user_settings()
            else:
                user = load_user_settings(user_id)
        except Exception as exc:
            log.warning("user_settings load failed (%s); falling back to env", exc)
            user = {}

        # MT-83: BYOK gate. If the user has pasted their own OR key into
        # ``user_settings.openrouter_api_key`` we MUST refuse the bearer
        # for non-Pro plans — otherwise the per-user sub-key (L4 cap)
        # and wallet (L3 quote) are bypassed entirely; OR sees a
        # different bearer token, our wallet never decrements, and a
        # Free user can ride paid models on their own quota. Pro is the
        # only tier where BYOK is contractually allowed; even there we
        # only honour the user's key as the bootstrap for OR Management
        # API calls (out of scope here) — runtime calls still ride the
        # per-user sub-key. Implementation: ignore the user's key for
        # any non-Pro caller (force the master/sub-key path), and emit a
        # WARNING audit line for Pro callers so the operator can spot
        # BYOK adoption against the contract.
        # MT-566: fail-closed BYOK gate. Pre-fix the non-Pro path silently
        # zeroed ``user_byok_key`` and fell through to the master key —
        # the user's settings UI showed "BYOK active" while every wire
        # call billed our master pool. Raise :class:`BYOKNotAllowed` so
        # the route can surface a 4xx and the user actually sees that
        # their key was rejected. The settings handler is responsible
        # for catching this on a save attempt; runtime call sites that
        # do not catch will surface 500/502 — by design, since silently
        # falling back is the bug we are fixing.
        user_byok_key = user.get("openrouter_api_key") or ""
        if user_byok_key:
            try:
                user_plan = _user_plan_for_byok(user_id)
            except Exception as exc:
                slog.warning(
                    "openrouter.byok_plan_lookup_failed",
                    user_id=str(user_id) if user_id is not None else None,
                    err=str(exc)[:200],
                )
                raise BYOKNotAllowed(
                    "Could not validate Pro plan for BYOK; refusing to "
                    "fall back to master key.",
                ) from exc
            if user_plan != "pro":
                slog.warning(
                    "openrouter.byok_blocked",
                    user_id=str(user_id) if user_id is not None else None,
                    plan=user_plan,
                    note="BYOK pasted by non-Pro user; refusing fallback.",
                )
                raise BYOKNotAllowed(
                    f"BYOK requires Pro plan (got plan={user_plan!r}).",
                )
            slog.warning(
                "openrouter.byok_in_use",
                user_id=str(user_id) if user_id is not None else None,
                plan=user_plan,
            )
        api_key = user_byok_key or s.api_key
        if not api_key:
            raise RuntimeError(
                "OpenRouter API key not set. Set OPENROUTER_API_KEY in the "
                "environment, or open /settings in the dashboard and paste "
                "it there.",
            )

        # MT-898: stash the master key + the initial bearer so per-call
        # refresh can fall back when BYOK gets revoked. ``_bearer_cached``
        # is the value injected on the next wire call (TTL-gated below).
        self._master_api_key = s.api_key or api_key
        self._bearer_cached = api_key
        self._bearer_cached_at = time.monotonic()
        self._bearer_kind_cached = "byok" if user_byok_key else "master"

        self._base = (base_url or user.get("base_url") or s.base_url).rstrip("/")
        self._default = model_default or user.get("model_default") or s.model_default
        self._fallback = (
            model_fallback or user.get("model_fallback") or s.model_fallback
        )
        log.info(
            "OpenRouterBackend configured: default=%s fallback=%s base_url=%s",
            self._default,
            self._fallback,
            self._base,
        )

        # MT-897: warn loudly when the resolved default model is paid and
        # the actor's plan cannot afford it. Pre-fix an absent-minded
        # ``OPENROUTER_MODEL_DEFAULT=anthropic/claude-sonnet-4.6`` env on
        # prod plan-gated every Free user with ZERO operator visibility —
        # they saw "scoring..." indefinitely while the flow logged
        # ``ScoringWithQuoteError: PlanGated`` once per cycle. The warning
        # below fires ONCE per (slug, plan) combo per process, so a
        # legitimate Pro override does not spam logs.
        self._maybe_warn_default_model_paid(user_id)

        # MT-898: drop ``Authorization`` from the long-lived client default
        # headers — bearer is now injected per ``_client.post()`` call so
        # BYOK revocation / rotation lands within ``_BYOK_BEARER_TTL_S``
        # (vs. flow lifetime). The other headers (Referer / Title /
        # Content-Type) are stable and stay baked in.
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=10.0),
            headers={
                "Content-Type": "application/json",
                "HTTP-Referer": "https://hireex.ai",
                "X-Title": "HireEx",
            },
        )

        # Resolve the N-tier agent chain (ticket A-02). Explicit ctor kwarg
        # wins; otherwise read ``settings.agent.llm.fallback_chain``. When
        # the configured chain is empty/missing, fall back to the legacy
        # two-tier (default, fallback) behaviour so the 2026-04-22 provider
        # interface still boots without the new TOML block.
        if ordered_chain is not None:
            self._chain: tuple[str, ...] = tuple(ordered_chain)
        else:
            configured = tuple(getattr(settings.agent.llm, "fallback_chain", ()))
            self._chain = configured or (self._default, self._fallback)

    def _maybe_warn_default_model_paid(self, user_id: Any | None) -> None:
        """MT-897: log a structured warning when ``_default`` is paid for a
        plan that will plan-gate the user.

        Pre-fix an env override to a paid model
        (``OPENROUTER_MODEL_DEFAULT=anthropic/claude-sonnet-4.6``) silently
        broke every Free user — quote_call raised ``PlanGated``, the
        scoring flow logged once per cycle, and the user's queue stayed
        unscored forever. The warning here makes the misconfiguration
        visible to the operator on the first backend ctor; the per-process
        dedup set keeps a legitimate Pro override from spamming logs.

        Best-effort: any catalog miss / plan-lookup error logs the gap
        and falls through silently — this hook is observability, not a
        hard gate.
        """
        from core.billing.pricing import PricingError, get_entry

        try:
            entry = get_entry(self._default)
        except PricingError:
            slog.warning(
                "openrouter.default_model_unknown",
                model=self._default,
                user_id=str(user_id) if user_id is not None else None,
                note="model_default not in pricing CATALOG; quote_call "
                "will raise on every paid path. Add to CATALOG or pin a "
                "free-tier slug.",
            )
            return
        if entry.tier_min == "free":
            return  # Free-tier default; everyone can hit it.
        try:
            plan = _user_plan_for_byok(user_id) if user_id is not None else "free"
        except Exception:  # observational; never fail ctor on lookup
            plan = "unknown"
        key = (self._default, plan)
        if key in _DEFAULT_MODEL_PAID_WARNED:
            return
        _DEFAULT_MODEL_PAID_WARNED.add(key)
        slog.warning(
            "openrouter.default_model_paid",
            model=self._default,
            tier_min=entry.tier_min,
            plan=plan,
            user_id=str(user_id) if user_id is not None else None,
            note="OPENROUTER_MODEL_DEFAULT pinned to a paid model — every "
            "actor whose plan does not cover the tier will be PlanGated. "
            "Verify the env override is intended for this deploy.",
        )

    async def _resolve_bearer(self) -> str:
        """Return the bearer token for the next wire call (MT-898).

        Uses a 30-second TTL cache so a long-lived flow does NOT round-trip
        the DB on every score, but a revoked / rotated BYOK key still
        propagates within half a minute. Fail-closed: any DB / plan lookup
        error falls back to the master key (the safer default — refusing
        to bill a tenant's now-bad BYOK is preferable to billing them
        silently after revocation).

        The plan re-check inside the refresh window catches Pro→Plus
        downgrades mid-flow: a user who was Pro at ctor time and dropped
        to Plus while the daemon was scoring keeps the BYOK header from
        ctor pre-MT-898; now the next ``_call`` re-validates and falls
        back to master.
        """
        # Hot path: still inside TTL — return cached bearer unchanged.
        now = time.monotonic()
        if (
            self._bearer_cached
            and (now - self._bearer_cached_at) < _BYOK_BEARER_TTL_S
        ):
            return self._bearer_cached

        # Cold path: TTL expired, re-resolve. user_id-less daemons keep
        # the original bearer (no DB row to refresh).
        if self._user_id is None:
            self._bearer_cached_at = now
            return self._bearer_cached

        try:
            user = load_user_settings(self._user_id)
        except Exception as exc:
            log.warning(
                "openrouter.bearer_refresh_failed user_id=%s err=%s — "
                "falling back to master",
                self._user_id,
                exc,
            )
            self._bearer_cached = self._master_api_key
            self._bearer_cached_at = now
            self._bearer_kind_cached = "master"
            return self._bearer_cached

        byok_key = (user.get("openrouter_api_key") or "").strip()
        next_bearer = self._master_api_key
        next_kind = "master"
        if byok_key:
            # Re-run the BYOK plan gate so a Pro→Plus downgrade clears
            # the BYOK header within the TTL window.
            try:
                plan = _user_plan_for_byok(self._user_id)
            except Exception:
                plan = "free"  # fail-closed
            if plan == "pro":
                next_bearer = byok_key
                next_kind = "byok"

        if next_kind != self._bearer_kind_cached:
            slog.info(
                "openrouter.bearer_resolved",
                user_id=str(self._user_id),
                kind=next_kind,
                previous_kind=self._bearer_kind_cached,
                ts=now,
            )
        self._bearer_cached = next_bearer
        self._bearer_cached_at = now
        self._bearer_kind_cached = next_kind
        return next_bearer

    async def _auth_header(self) -> dict[str, str]:
        """Return the per-call ``Authorization`` header dict.

        Thin shim over :meth:`_resolve_bearer` so the two hot paths
        (``_call`` JSON + ``_call_text``) share one wire format.
        """
        return {"Authorization": f"Bearer {await self._resolve_bearer()}"}

    async def complete(self, *, prompt: str, response_model: type[M]) -> M:
        """Call the default model; fall back to the secondary on retryable failure.

        MT-890: honours ``fallback_chain_max_billable_cents`` before
        attempting the fallback tier.  The primary's 2-attempt tenacity
        burns roughly ``rack x 2`` worth of wire calls; if that plus the
        fallback's rack already exceeds the configured cap we bail with
        the original exception rather than doubling paid spend on a
        second doomed tier.
        """
        try:
            return await self._call(prompt, response_model, model=self._default)
        except _RETRYABLE as exc:
            primary_rack = _tier_rack_cents(self._default)
            fallback_rack = _tier_rack_cents(self._fallback)
            cap = _resolve_chain_budget_cents()
            if round(primary_rack * 2) + fallback_rack > cap:
                slog.warning(
                    "openrouter_complete_budget_exhausted",
                    default=self._default,
                    fallback=self._fallback,
                    spent_cents=round(primary_rack * 2),
                    cap_cents=cap,
                )
                raise
            log.warning(
                "primary model %s failed (%s); falling back to %s",
                self._default,
                exc.__class__.__name__,
                self._fallback,
            )
            return await self._call(prompt, response_model, model=self._fallback)

    async def complete_text_chain(
        self,
        *,
        prompt: str,
        chain: Sequence[str] | None = None,
        max_tokens: int = 4000,
        temperature: float = 0.2,
        validate: Callable[[str], None] | None = None,
        per_tier_timeout_s: float | None = None,
    ) -> tuple[str, str, int]:
        """N-tier fallback returning raw completion text (no JSON coercion).

        Mirror of :meth:`complete_chain` for callers that need to parse the
        response themselves (e.g. tag-delimited JSON blocks where
        ``response_format=json_object`` would strip the wrapper).
        Caching is intentionally disabled — this path is used by ad-hoc
        flows (resume → profile extraction) where the user expects fresh
        output on every click.

        MT-939: ``validate`` lets the caller treat a content-shaped
        failure (e.g. HTTP-200 with no ``<profile_json>`` block) as a
        tier-fall-through condition. Pre-MT-939 the chain only escalated
        on ``_RETRYABLE`` (transport / 5xx / pydantic); a free model
        that returned prose-only text on tier 0 burned the request and
        the caller's parser failed downstream — so the next tier was
        never attempted. ``validate`` MUST raise :class:`ValueError` to
        advance the walk; any other exception bubbles unchanged.

        Args:
            prompt: User prompt body.
            chain: Optional override; ``None`` uses the backend-wide
                chain.
            max_tokens: Upper bound on completion length.
            temperature: Sampling temperature (0.0-2.0).
            validate: Optional sync content validator. When provided, it
                runs against the tier's response text after a successful
                wire call. A :class:`ValueError` from the validator
                triggers a tier-fall-through (recorded in ``attempts``);
                any other exception propagates unchanged.
            per_tier_timeout_s: Optional wall-clock cap on each tier's
                wire call. Used by latency-sensitive flows (onboarding
                extraction caps each tier at 30 s so the whole chain
                stays under 90 s of the user's patience).

        Returns:
            ``(content, model_used, tokens_used)`` tuple from the first
            successful tier. ``tokens_used`` is the provider-reported
            total (prompt + completion); 0 if the provider omitted it.

        Raises:
            AllTiersExhausted: Every tier exhausted its 2-attempt budget
                or failed validation.
        """
        tiers: tuple[str, ...] = tuple(chain) if chain is not None else self._chain
        if not tiers:
            tiers = (self._default, self._fallback)

        # MT-563: mirror the MT-86 chain-budget cap from ``complete_chain``.
        # A 6-tier paid chain × 2-attempt tenacity could otherwise bill
        # the master key 12 wire calls per logical request when every
        # tier 502s. Cap defaults to 5¢ (one Sonnet call) and reads the
        # same setting key as the JSON-coercing path so the operator
        # tunes both via one knob. Extracted to ``_resolve_chain_budget_cents``
        # so the two chain walkers stay in lock-step.
        chain_budget_cents = _resolve_chain_budget_cents()
        spent_cents = 0

        attempts: list[tuple[int, str, BaseException]] = []
        for tier_index, model in enumerate(tiers):
            tier_rack = _tier_rack_cents(model)
            if spent_cents + tier_rack > chain_budget_cents:
                slog.warning(
                    "openrouter_text_chain_budget_exhausted",
                    tier_index=tier_index,
                    model=model,
                    spent_cents=spent_cents,
                    cap_cents=chain_budget_cents,
                )
                break
            t0 = time.perf_counter()
            try:
                call_coro = self._call_text(
                    prompt,
                    model=model,
                    max_tokens=max_tokens,
                    temperature=temperature,
                )
                if per_tier_timeout_s is not None:
                    content, tokens = await asyncio.wait_for(
                        call_coro,
                        timeout=per_tier_timeout_s,
                    )
                else:
                    content, tokens = await call_coro
            except _RETRYABLE as exc:
                # Budget burns regardless — OR billed the wire attempts.
                spent_cents += round(tier_rack * 2)  # 2-attempt tenacity
                duration_ms = int((time.perf_counter() - t0) * 1000)
                slog.warning(
                    "openrouter_text_tier_failed",
                    tier_index=tier_index,
                    model=model,
                    duration_ms=duration_ms,
                    outcome="retryable_exhausted",
                    exc_type=exc.__class__.__name__,
                )
                attempts.append((tier_index, model, exc))
                # MT-159 / MT-563: persist the failed-tier row so the
                # cost canary sees the master-key burn from text-chain
                # walks too.
                await self._audit_failed_tier(model=model, exc=exc)
                continue
            except TimeoutError as exc:
                # MT-939: per-tier wall-clock cap kicked. Burn the rack
                # rate (the wire call is in flight even if we cancel
                # the awaitable) and walk to the next tier.
                spent_cents += round(tier_rack)
                duration_ms = int((time.perf_counter() - t0) * 1000)
                slog.warning(
                    "openrouter_text_tier_timeout",
                    tier_index=tier_index,
                    model=model,
                    duration_ms=duration_ms,
                    timeout_s=per_tier_timeout_s,
                )
                attempts.append((tier_index, model, exc))
                await self._audit_failed_tier(model=model, exc=exc)
                continue

            # MT-939: a successful wire call still has to clear the
            # caller's content validator before we declare the tier
            # good. A ``ValueError`` here means the response body is
            # shaped wrong (no JSON block, missing wrapper) — escalate
            # to the next tier so the user does not see a "Try again"
            # copy on what is actually a recoverable model hiccup.
            if validate is not None:
                try:
                    validate(content)
                except ValueError as exc:
                    spent_cents += round(tier_rack)
                    duration_ms = int((time.perf_counter() - t0) * 1000)
                    slog.warning(
                        "openrouter_text_tier_validation_failed",
                        tier_index=tier_index,
                        model=model,
                        duration_ms=duration_ms,
                        outcome="validation_failed",
                        err=str(exc)[:120],
                    )
                    attempts.append((tier_index, model, exc))
                    continue

            duration_ms = int((time.perf_counter() - t0) * 1000)
            slog.info(
                "openrouter_text_tier_ok",
                tier_index=tier_index,
                model=model,
                duration_ms=duration_ms,
                outcome="ok",
            )
            return content, model, tokens

        raise AllTiersExhausted(attempts)

    async def _call_text(
        self,
        prompt: str,
        *,
        model: str,
        max_tokens: int,
        temperature: float,
    ) -> tuple[str, int]:
        """Single-model text completion with the standard tenacity loop."""
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(2),
            wait=wait_exponential(multiplier=1, min=2, max=10),
            retry=retry_if_exception(_is_retryable),
            reraise=True,
        ):
            with attempt:
                # MT-898: refresh-on-call so a revoked / rotated BYOK key
                # propagates within ``_BYOK_BEARER_TTL_S`` instead of the
                # flow lifetime.
                r = await self._client.post(
                    f"{self._base}/chat/completions",
                    headers=await self._auth_header(),
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                    },
                )
                r.raise_for_status()
                body = r.json()
                if isinstance(body, dict) and body.get("error") is not None:
                    err = body["error"]
                    msg = (
                        err.get("message") or err.get("code") or str(err)
                        if isinstance(err, dict)
                        else str(err)
                    )
                    raise OpenRouterPayloadError(
                        f"openrouter error payload: {msg}",
                    )
                choices = body.get("choices") if isinstance(body, dict) else None
                if not choices:
                    raise OpenRouterPayloadError(
                        "openrouter response missing 'choices'",
                    )
                try:
                    content = choices[0]["message"]["content"]
                except (KeyError, IndexError, TypeError) as exc:
                    raise OpenRouterPayloadError(
                        f"openrouter 'choices[0].message.content' missing: {exc}",
                    ) from exc
                usage = body.get("usage") if isinstance(body, dict) else None
                tokens = (
                    int(usage.get("total_tokens", 0))
                    if isinstance(
                        usage,
                        dict,
                    )
                    else 0
                )
                # MT-892: capture id + token split for ``consume_for_completion``
                # callers (archetype / auto_profile / settings) — same per-Task
                # ``ContextVar`` plumbing as :meth:`_call`. See the module-level
                # docstring on ``_last_call_meta_var`` for the rationale.
                _capture_last_call_meta(body, usage)
                return str(content), tokens
        raise RuntimeError("unreachable: AsyncRetrying exhausted without reraising")

    async def complete_chain(
        self,
        *,
        prompt: str,
        response_model: type[M],
        chain: Sequence[str] | None = None,
    ) -> M:
        """Ordered N-tier fallback across free OpenRouter models (A-02).

        Walks ``chain`` (or the ctor-configured :attr:`_chain` when ``chain``
        is None). Each tier runs through :meth:`_call`, which already has its
        own 2-attempt tenacity loop and per-``(model, prompt)`` Redis cache
        key (``f"{model}|{prompt}"``), so tiers are independent cache slots.
        On :data:`_RETRYABLE` exhaustion the next tier is attempted; when
        every tier fails, :class:`AllTiersExhausted` is raised with the
        per-tier last-exception trail.

        Billable-call ceiling per call is ``len(chain) * 2`` (tenacity
        ``stop_after_attempt(2)`` inside ``_call`` times N tiers).

        Args:
            prompt: user prompt body (same semantics as :meth:`complete`).
            response_model: pydantic v2 model the JSON body must validate
                against.
            chain: optional override; ``None`` uses the backend-wide chain.

        Returns:
            Validated ``response_model`` from the first successful tier.

        Raises:
            AllTiersExhausted: every tier exhausted its 2-attempt budget.

        MT-159: every tier that hits the wire and fails is now audited
        via :meth:`_audit_failed_tier`. The wallet path was billing the
        user only for the winning tier; the OR master-key paid for every
        tier that returned a 4xx/2xx-with-broken-body. The cost canary's
        unfunded-gap telemetry stayed silent because no row existed for
        the failed attempts. With the audit row, the canary surfaces the
        master-key burn within one daily sweep instead of waiting for
        the OR cap to trip.
        """
        tiers: tuple[str, ...] = tuple(chain) if chain is not None else self._chain
        if not tiers:
            # Legacy back-compat: mirror the 2-tier ``complete()`` chain.
            tiers = (self._default, self._fallback)

        # MT-86: cap the cumulative billable wire spend across tiers so
        # a flaky paid chain (Sonnet 502 → Haiku 502 → GPT-5-mini 200)
        # cannot multiply per-logical-request OR cost. The cap defaults
        # to 5¢ (about one Sonnet call) and is configurable via
        # ``settings.openrouter.fallback_chain_max_billable_cents``.
        # Budget is consumed on every WIRE call we attempted, not just
        # billable success — failed attempts also burn OR's accounting.
        # Extracted to ``_resolve_chain_budget_cents`` /
        # ``_tier_rack_cents`` so the JSON path and the text path share
        # one source of truth (Sonar S4144).
        chain_budget_cents = _resolve_chain_budget_cents()
        spent_cents = 0

        attempts: list[tuple[int, str, BaseException]] = []
        for tier_index, model in enumerate(tiers):
            tier_rack = _tier_rack_cents(model)
            # If this tier would push us over budget, bail early with a
            # synthetic exhaustion rather than billing OR for a doomed
            # logical request.
            if spent_cents + tier_rack > chain_budget_cents:
                slog.warning(
                    "openrouter_chain_budget_exhausted",
                    tier_index=tier_index,
                    model=model,
                    spent_cents=spent_cents,
                    cap_cents=chain_budget_cents,
                )
                break
            t0 = time.perf_counter()
            try:
                result = await self._call(prompt, response_model, model=model)
            except _RETRYABLE as exc:
                # Budget burns regardless — OR billed the wire attempts.
                spent_cents += round(tier_rack * 2)  # 2-attempt tenacity
                duration_ms = int((time.perf_counter() - t0) * 1000)
                slog.warning(
                    "openrouter_tier_failed",
                    tier_index=tier_index,
                    model=model,
                    duration_ms=duration_ms,
                    outcome="retryable_exhausted",
                    exc_type=exc.__class__.__name__,
                )
                attempts.append((tier_index, model, exc))
                # MT-159: persist the failed-tier row so the cost canary
                # sees the master-key burn. Best-effort — the wallet
                # write must not crash the chain walk.
                await self._audit_failed_tier(model=model, exc=exc)
                continue
            duration_ms = int((time.perf_counter() - t0) * 1000)
            slog.info(
                "openrouter_tier_ok",
                tier_index=tier_index,
                model=model,
                duration_ms=duration_ms,
                outcome="ok",
            )
            return result

        raise AllTiersExhausted(attempts)

    async def _audit_failed_tier(
        self,
        *,
        model: str,
        exc: BaseException,
    ) -> None:
        """Insert a ``model_calls(status='failed_tier')`` row (MT-159).

        Uses the catalog's rack rate as a conservative
        ``cost_cents_actual`` (we cannot reach OR's
        ``fetch_generation_cost`` because the response was malformed or
        the request 4xx'd before billing). ``cost_cents_charged=0``: the
        user is never billed for failed tiers. Best-effort: a DB blip
        must not crash the chain walk.
        """
        # Lazy imports keep the wallet / DB out of the LLM module's hot
        # import graph; this audit hook is the only seam that needs them.
        try:
            from sqlalchemy import text as _text

            from core.billing.pricing import PricingError, get_entry
            from core.db.engine import get_session
        except Exception:
            return
        if self._user_id is None:
            return  # No tenant attribution possible.
        try:
            entry = get_entry(model)
            rack = round(float(entry.rack_cents_per_call))
            tier_min = entry.tier_min
        except (PricingError, AttributeError, ValueError):
            rack = 0
            tier_min = "free"
        repr_ = f"{type(exc).__name__}: {str(exc)[:200]}"
        try:
            async with get_session() as session:
                await session.execute(
                    _text(
                        "INSERT INTO model_calls "
                        "(user_id, model, cost_cents_actual, "
                        " cost_cents_charged, tier_min, status) "
                        "VALUES (:uid, :model, :rack, 0, :tier, "
                        "        'failed_tier')",
                    ),
                    {
                        "uid": str(self._user_id),
                        "model": model,
                        "rack": rack,
                        "tier": tier_min,
                    },
                )
                await session.commit()
        except Exception:
            log.debug(
                "openrouter.audit_failed_tier_skipped model=%s err=%s",
                model,
                repr_,
                exc_info=True,
            )

    async def _call(
        self,
        prompt: str,
        response_model: type[M],
        *,
        model: str,
    ) -> M:
        # MT-128: include the response-model schema in the cache key so a
        # ``JobScore`` axis added between deploys does NOT serve a stale
        # cached body that fails ``model_validate_json``. Also fold in
        # temperature + ``response_format`` so any future caller that
        # tweaks sampling does not collide with this code path's cache.
        cache_key = _build_cache_key(model, prompt, response_model)
        # Lazy import: keep Redis off the import graph for test/CLI paths
        # that never touch the LLM.
        try:
            from core.cache.redis_helper import cache as _redis_cache
        except Exception as exc:
            log.debug("redis helper unavailable (%s); skipping LLM cache", exc)
            _redis_cache = None

        if _redis_cache is not None:
            cached = await _redis_cache.get_llm_response(cache_key)
            if cached is not None:
                log.info("openrouter cache_hit=1 model=%s", model)
                # T-505: count the hit so the score proc can attribute
                # "duplicates" (= cached scorings) in its metrics row.
                self._stats_cache_hits += 1
                return response_model.model_validate_json(cached)

        # T-505: count each retry attempt past the first. Tenacity yields
        # the attempt number (1-indexed) on every loop turn — a value > 1
        # means we retried at least once. Accumulation happens per _call,
        # so a two-attempt burst inside a 2-tier chain contributes 1 retry
        # on tier 0 and, if the tier fails, another 0/1 on tier 1.
        attempt_count = 0
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(2),
            wait=wait_exponential(multiplier=1, min=2, max=10),
            retry=retry_if_exception(_is_retryable),
            reraise=True,
        ):
            attempt_count += 1
            if attempt_count > 1:
                self._stats_retries += 1
            with attempt:
                # MT-898: refresh-on-call so a revoked / rotated BYOK key
                # propagates within ``_BYOK_BEARER_TTL_S`` instead of the
                # flow lifetime.
                r = await self._client.post(
                    f"{self._base}/chat/completions",
                    headers=await self._auth_header(),
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": prompt}],
                        "response_format": {"type": "json_object"},
                        "temperature": 0.1,
                    },
                )
                r.raise_for_status()
                body = r.json()
                # OpenRouter sometimes returns HTTP 200 carrying an
                # ``error`` object (rate-limit, upstream provider outage,
                # empty completion) instead of the expected
                # ``choices`` array. Surface the provider's message so
                # the retry/fallback layer has something actionable,
                # rather than crashing with ``KeyError: 'choices'``.
                if isinstance(body, dict) and body.get("error") is not None:
                    err = body["error"]
                    if isinstance(err, dict):
                        msg = err.get("message") or err.get("code") or str(err)
                    else:
                        msg = str(err)
                    raise OpenRouterPayloadError(f"openrouter error payload: {msg}")
                choices = body.get("choices") if isinstance(body, dict) else None
                if not choices:
                    raise OpenRouterPayloadError(
                        f"openrouter response missing 'choices' (keys={list(body) if isinstance(body, dict) else type(body).__name__})",
                    )
                try:
                    content = choices[0]["message"]["content"]
                except (KeyError, IndexError, TypeError) as exc:
                    raise OpenRouterPayloadError(
                        f"openrouter 'choices[0].message.content' missing: {exc}",
                    ) from exc
                # Validate first — we only cache responses that parse into
                # the target model so a poisoned cache can't outlive the
                # current process.
                parsed = response_model.model_validate_json(content)
                # T-505: accumulate tokens spent on the wire — cache hits
                # short-circuit above, so every increment here is a paid
                # call.
                usage = body.get("usage") if isinstance(body, dict) else None
                if isinstance(usage, dict):
                    with contextlib.suppress(TypeError, ValueError):
                        self._stats_tokens += int(usage.get("total_tokens", 0))
                # MT-892: capture the OR generation id + per-call token
                # split so the scoring worker's ``extract_meta`` hook can
                # look up the AUTHORITATIVE per-call USD-cents via
                # ``fetch_generation_cost(gen_id)``. Pre-MT-892 the wallet
                # consume step fell back to the catalog rack rate (~0.45¢
                # for Sonnet) on every paid call — a 5-50x under-
                # attribution because real prompts are 5k-30k tokens and
                # the catalog rack is anchored at the smallest typical
                # shape. Stored on the per-Task ``ContextVar`` so the
                # scoring fan-out's concurrent ``_score_one`` tasks do
                # not clobber each other's meta.
                _capture_last_call_meta(body, usage)
                if _redis_cache is not None:
                    await _redis_cache.set_llm_response(cache_key, content)
                return parsed
        raise RuntimeError("unreachable: AsyncRetrying exhausted without reraising")

    def pop_last_call_meta(self) -> _LastCallMeta:
        """Return + reset the last successful ``_call`` / ``_call_text`` meta.

        MT-892: returns ``(prompt_tokens, completion_tokens,
        generation_id)`` captured from the most recent OpenRouter
        ``/chat/completions`` HTTP-200 body in the calling asyncio task's
        context. Resets the slot to ``(None, None, None)`` so a follow-up
        pop reflects only fresh activity.

        Used by:
            * :func:`core.scoring.with_quote.score_and_persist_with_wallet`'s
              ``extract_meta`` hook to look up the authoritative per-call
              USD-cents via ``fetch_generation_cost``.
            * :func:`core.profile.archetype_classifier`'s
              ``consume_for_completion`` debit so the wallet's
              ``model_calls.cost_cents_actual`` carries the OR-side truth
              instead of the catalog rack-rate floor.

        Safe to call when no LLM call has run yet — returns the
        ``(None, None, None)`` sentinel, which downstream consumers
        treat as "no authoritative data; fall back to catalog rack".

        Returns:
            Three-tuple ``(prompt_tokens, completion_tokens,
            generation_id)``; any field is ``None`` when the OR
            response did not carry it (or no call has fired yet).
        """
        meta = _last_call_meta_var.get()
        _last_call_meta_var.set((None, None, None))
        return meta

    def pop_call_stats(self) -> tuple[int, int, int]:
        """Return ``(tokens, retries, cache_hits)`` since last pop and reset.

        Used by the scoring worker to attribute per-job telemetry to the
        Redis metrics hash (T-505). Not thread-safe, but the backend runs
        on a single asyncio loop so atomicity is trivial.
        """
        tokens = self._stats_tokens
        retries = self._stats_retries
        cache_hits = self._stats_cache_hits
        self._stats_tokens = 0
        self._stats_retries = 0
        self._stats_cache_hits = 0
        return tokens, retries, cache_hits

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()
