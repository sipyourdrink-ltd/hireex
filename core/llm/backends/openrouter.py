"""OpenRouter scoring backend (also serves local Ollama models).

Direct ``httpx`` client against an OpenAI-compatible
``/chat/completions`` endpoint: OpenRouter on the user's own key, or the
user's own Ollama server when their LLM mode is ``local`` (see
:mod:`core.llm.local`). In local mode every call — every tier, every
override — goes to the local server with no key, on Ollama's native
``/api/chat`` with ``options.num_ctx`` set (the OpenAI-compatible endpoint
cannot set the context window; :func:`core.llm.local.local_num_ctx`); the
answer is mapped back to the chat-completions shape. One retry layer (tenacity); provider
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
from core.llm.errors import UserApiKeyMissingError  # noqa: F401  # re-exported
from core.llm.impersonation import refuse_llm_during_impersonation
from core.llm.local import (
    MODE_LOCAL,
    MODE_NONE,
    effective_base_url,
    ensure_safe_target,
    llm_mode,
    ollama_chat_body,
    ollama_chat_url,
    openai_shape,
)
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
# sentinel; callers that do not invoke ``pop_last_call_meta`` are
# unaffected.
_LastCallMeta = tuple[int | None, int | None, str | None]
_last_call_meta_var: contextvars.ContextVar[_LastCallMeta] = contextvars.ContextVar(
    "openrouter_last_call_meta",
    default=(None, None, None),
)


class OpenRouterPayloadError(Exception):
    """HTTP-200 but the body is malformed or carries an ``error`` field.

    OpenRouter (and the upstream providers it proxies) sometimes returns
    200 with ``{"error": {...}}`` instead of the expected
    ``{"choices": [...]}`` when the chosen model is rate-limited,
    temporarily unavailable, or returns empty content. Surfacing that
    case as ``KeyError: 'choices'`` buried the root cause; now we raise
    this dedicated retryable exception with the provider's own message.
    """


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


# Model id reported by the last successful OpenRouter response in this
# task's context (the tier that answered, which may be a fallback). Read by
# :meth:`OpenRouterBackend.pop_last_call_model`.
_last_call_model_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "openrouter_last_call_model",
    default=None,
)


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
    model = body.get("model") if isinstance(body, dict) else None
    _last_call_model_var.set(model if isinstance(model, str) and model else None)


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


# MT-898: per-instance bearer-refresh TTL. 30s is short enough that a
# revoked BYOK key clears within half a minute on long-lived flows but
# long enough that the per-call DB round-trip stays out of the hot path.
_BYOK_BEARER_TTL_S: float = 30.0


def _initial_bearer(
    user_id: Any | None,
    *,
    user_key: str,
    operator_key: str,
    lookup_failed: bool,
) -> tuple[str, str]:
    """Return ``(bearer, kind)`` for a new backend.

    A backend built for a user runs only on that user's key and raises
    :class:`UserApiKeyMissingError` without one. A backend without a user
    runs only in a CLI or evaluation command that opted in
    (:mod:`core.llm.operator_key`), on the operator's ``OPENROUTER_API_KEY``;
    anywhere else it is refused, so no user-facing path can reach an
    installation-wide key or another user's stored key.
    """
    if user_id is not None:
        if not user_key:
            raise UserApiKeyMissingError(user_id, lookup_failed=lookup_failed)
        return user_key, "byok"
    from core.llm.operator_key import OperatorKeyNotAllowedError, operator_key_allowed

    if not operator_key_allowed():
        raise OperatorKeyNotAllowedError("A model call without a user")
    if not operator_key:
        raise RuntimeError(
            "OpenRouter API key not set. Set OPENROUTER_API_KEY in the "
            "environment for operator-level jobs.",
        )
    return operator_key, "master"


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
        # No model call while an admin impersonates a user: it would spend
        # the user's own key on the operator's initiative.
        refuse_llm_during_impersonation(user_id)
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
        # Actor id: selects whose key is used for every wire call.
        self._user_id: Any | None = user_id
        # MT-898: the bearer is resolved per-call (not baked into
        # ``self._client.headers``) so revocation / rotation of a user's
        # key propagates within ``_BYOK_BEARER_TTL_S`` instead of the
        # flow lifetime (which can be hours / unbounded for daemon-mode
        # scoring). The operator (master) key is used only by backends
        # built without a user (daemons, boot probes); a backend built for
        # a user never falls back to it.
        self._master_api_key: str = ""
        self._bearer_cached: str = ""
        self._bearer_cached_at: float = 0.0
        # "master" | "byok" | "none" (user-scoped, no key on file)
        self._bearer_kind_cached: str = "master"
        self._injected_client = client
        s = settings.openrouter

        # MT-90: prefer the actor's user_settings row (MT-50). Zero-arg
        # ``load_user_settings()`` falls back to admin defaults and is
        # only used by daemons / boot probes that cannot thread a real
        # actor. Routes always pass ``user_id`` so the call runs on that
        # user's own key. MT-111: emit a structured warning on
        # zero-arg construction so unscoped sites are grep-able.
        settings_lookup_failed = False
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
            log.warning("user_settings load failed (%s)", exc)
            settings_lookup_failed = True
            user = {}

        # Local mode: the user's own Ollama server, no key, no other host.
        # Constructor overrides (base URL, models, chain) are ignored so a
        # caller cannot route a local-mode user's call elsewhere.
        self._local = user_id is not None and llm_mode(user) == MODE_LOCAL
        if self._local:
            self._init_local(user, user_id)
            return
        if user_id is not None and (user.get("backend") or "").strip() == MODE_NONE:
            # The user switched AI features off; a stored key stays unused.
            raise UserApiKeyMissingError(user_id)

        # Bring-your-own-key: the key the user pasted into
        # ``user_settings.openrouter_api_key`` is the bearer for every call
        # made for that user, on every plan, and OpenRouter bills it to the
        # user. A backend built for a user never falls back to the
        # operator's key: building one for a user without a key raises
        # :class:`UserApiKeyMissingError`, and so does a call after the key
        # is removed (see :meth:`_resolve_bearer`).
        user_byok_key = (user.get("openrouter_api_key") or "").strip()
        if user_byok_key:
            slog.info(
                "openrouter.byok_in_use",
                user_id=str(user_id) if user_id is not None else None,
            )
        api_key, self._bearer_kind_cached = _initial_bearer(
            user_id,
            user_key=user_byok_key,
            operator_key=s.api_key,
            lookup_failed=settings_lookup_failed,
        )
        if user_id is None:
            self._master_api_key = api_key

        # MT-898: ``_bearer_cached`` is the value injected on the next wire
        # call (TTL-gated in :meth:`_resolve_bearer`).
        self._bearer_cached = api_key
        self._bearer_cached_at = time.monotonic()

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

        # MT-898: drop ``Authorization`` from the long-lived client default
        # headers — bearer is now injected per ``_client.post()`` call so
        # BYOK revocation / rotation lands within ``_BYOK_BEARER_TTL_S``
        # (vs. flow lifetime). The other headers (Referer / Title /
        # Content-Type) are stable and stay baked in. ``HTTP-Referer``
        # is operator-set (``OPENROUTER_HTTP_REFERER``) and omitted when
        # unset so no attribution is sent on the operator's behalf.
        default_headers = {
            "Content-Type": "application/json",
            "X-Title": "HireEx",
        }
        referer = (getattr(s, "http_referer", "") or "").strip()
        if referer:
            default_headers["HTTP-Referer"] = referer
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=10.0),
            headers=default_headers,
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

    def _init_local(self, user: dict[str, Any], user_id: Any) -> None:
        """Configure the backend for the user's local Ollama server.

        Raises:
            UserApiKeyMissingError: local mode is selected but no model is
                chosen yet (the feature is off until the user picks one).
        """
        model = (user.get("llm_local_model") or "").strip()
        if not model:
            raise UserApiKeyMissingError(user_id, local_model_missing=True)
        # The user's own address only in single-user mode; otherwise the
        # operator's (``core.llm.local.effective_base_url``).
        self._local_root = effective_base_url(user)
        self._base = self._local_root + "/v1"
        self._default = model
        self._fallback = model
        self._chain = (model,)
        self._bearer_kind_cached = "local"
        log.info("OpenRouterBackend configured for local model %s at %s", model, self._base)
        if self._injected_client is not None:
            self._client = self._injected_client
            return
        # Local generation can be slow on a laptop; the user's own server is
        # reached directly (no proxy from the environment, no redirects).
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(300.0, connect=5.0),
            headers={"Content-Type": "application/json"},
            follow_redirects=False,
            trust_env=False,
        )

    def _tiers(self, chain: Sequence[str] | None) -> tuple[str, ...]:
        """Return the model tiers for one call; local mode has exactly one."""
        if self._local:
            return self._chain
        tiers: tuple[str, ...] = tuple(chain) if chain is not None else self._chain
        return tiers or (self._default, self._fallback)

    async def _resolve_bearer(self) -> str:
        """Return the bearer token for the next wire call (MT-898).

        Uses a 30-second TTL cache so a long-lived flow does NOT round-trip
        the DB on every score, but a revoked / rotated user key still
        propagates within half a minute. A backend built for a user only
        ever uses that user's key: when none is on file the call raises
        :class:`UserApiKeyMissingError`; a settings lookup error keeps the
        user's last known key, or raises when there is none.

        Raises:
            UserApiKeyMissingError: the backend is user-scoped and the user has
                no model-provider key on file.
            LLMBlockedDuringImpersonationError: an admin is impersonating
                the user in the current request.
        """
        # Checked on every call, not only at construction: a backend built
        # outside the request must not run inside an impersonated one.
        refuse_llm_during_impersonation(self._user_id)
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
            if self._bearer_cached:
                log.warning(
                    "openrouter.bearer_refresh_failed user_id=%s err=%s — "
                    "keeping the user's last known key",
                    self._user_id,
                    exc,
                )
                self._bearer_cached_at = now
                return self._bearer_cached
            log.warning(
                "openrouter.bearer_refresh_failed user_id=%s err=%s — "
                "no user key on file",
                self._user_id,
                exc,
            )
            raise UserApiKeyMissingError(self._user_id, lookup_failed=True) from exc

        byok_key = (user.get("openrouter_api_key") or "").strip()
        # A removed or rotated user key propagates within the TTL window.
        next_bearer = byok_key
        next_kind = "byok" if byok_key else "none"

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
        if not next_bearer:
            raise UserApiKeyMissingError(self._user_id)
        return next_bearer

    def _chat_request(
        self,
        model: str,
        prompt: str,
        *,
        json_mode: bool,
        temperature: float,
        max_tokens: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """URL and body of one chat call.

        Local mode: Ollama's native ``/api/chat`` with ``options.num_ctx``
        (and ``format: json`` for structured answers). Otherwise the
        OpenAI-compatible ``/chat/completions`` body, unchanged.
        """
        messages = [{"role": "user", "content": prompt}]
        if self._local:
            return ollama_chat_url(self._local_root), ollama_chat_body(
                model,
                messages,
                json_mode=json_mode,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        body: dict[str, Any] = {"model": model, "messages": messages}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        body["temperature"] = temperature
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        return f"{self._base}/chat/completions", body

    async def _auth_header(self) -> dict[str, str]:
        """Return the per-call ``Authorization`` header dict.

        Thin shim over :meth:`_resolve_bearer` so the two hot paths
        (``_call`` JSON + ``_call_text``) share one wire format.
        """
        if self._local:
            # Ollama needs no key; nothing is sent. A local call still runs
            # for the user, so the per-call impersonation refusal applies,
            # and the server address is re-resolved and checked against
            # link-local / metadata ranges before every call.
            refuse_llm_during_impersonation(self._user_id)
            await ensure_safe_target(self._local_root)
            return {}
        return {"Authorization": f"Bearer {await self._resolve_bearer()}"}

    async def complete(self, *, prompt: str, response_model: type[M]) -> M:
        """Call the default model; fall back to the secondary on retryable failure."""
        try:
            return await self._call(prompt, response_model, model=self._default)
        except _RETRYABLE as exc:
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
        tiers = self._tiers(chain)

        attempts: list[tuple[int, str, BaseException]] = []
        for tier_index, model in enumerate(tiers):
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
                continue
            except TimeoutError as exc:
                # MT-939: per-tier wall-clock cap kicked; walk to the
                # next tier.
                duration_ms = int((time.perf_counter() - t0) * 1000)
                slog.warning(
                    "openrouter_text_tier_timeout",
                    tier_index=tier_index,
                    model=model,
                    duration_ms=duration_ms,
                    timeout_s=per_tier_timeout_s,
                )
                attempts.append((tier_index, model, exc))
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
                url, payload = self._chat_request(
                    model,
                    prompt,
                    json_mode=False,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                r = await self._client.post(
                    url,
                    headers=await self._auth_header(),
                    json=payload,
                )
                r.raise_for_status()
                body = openai_shape(r.json()) if self._local else r.json()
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
                # MT-892: capture id + token split — same per-Task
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
        """
        tiers = self._tiers(chain)

        attempts: list[tuple[int, str, BaseException]] = []
        for tier_index, model in enumerate(tiers):
            t0 = time.perf_counter()
            try:
                result = await self._call(prompt, response_model, model=model)
            except _RETRYABLE as exc:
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
                url, payload = self._chat_request(
                    model, prompt, json_mode=True, temperature=0.1
                )
                r = await self._client.post(
                    url,
                    headers=await self._auth_header(),
                    json=payload,
                )
                r.raise_for_status()
                body = openai_shape(r.json()) if self._local else r.json()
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
                # split so the scoring worker can record token usage on
                # the score row. Stored on the per-Task ``ContextVar`` so
                # the scoring fan-out's concurrent ``_score_one`` tasks do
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

        Used by the scoring flow to record prompt / completion token
        counts on ``job_scores``.

        Safe to call when no LLM call has run yet — returns the
        ``(None, None, None)`` sentinel.

        Returns:
            Three-tuple ``(prompt_tokens, completion_tokens,
            generation_id)``; any field is ``None`` when the OR
            response did not carry it (or no call has fired yet).
        """
        meta = _last_call_meta_var.get()
        _last_call_meta_var.set((None, None, None))
        return meta

    def pop_last_call_model(self) -> str | None:
        """Return + reset the model id of the last successful response.

        This is the model that actually answered (a fallback tier when the
        default failed), as reported by OpenRouter; ``None`` when no call
        has run in this task's context or the response named no model.
        """
        model = _last_call_model_var.get()
        _last_call_model_var.set(None)
        return model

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
