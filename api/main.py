"""FastAPI app factory for the HireEx bridge.

The app registers the core routers (``health``, ``jobs``, ``settings``,
``prompts``, ``rescore``, ``procs``, ``profile``) and a CORS middleware.
Every router except the public set (``/healthz``, ``/auth/*``) is gated
by ``api.deps.auth.get_current_user`` — see MT-02.

CORS allow-list:

* Production: only ``settings.web.public_origin`` (e.g.
  ``https://app.example.com``).
* Dev (``settings.web.cors_dev=True``): also accepts
  ``http://localhost:3000`` / ``http://127.0.0.1:3000`` so a local
  Next.js dev server can hit the API without TLS.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
import logging

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from api import supervisor
from api.deps.auth import get_current_user, require_admin
from api.middleware.auth_trace import AuthTraceMiddleware
from api.middleware.host_allowlist import HostAllowlistMiddleware
from api.middleware.rate_limiter import (
    AuthRateLimitedError,
    RateLimiterMiddleware,
)
from api.middleware.trace_id import TraceIdMiddleware
from api.routes import (
    alerts,
    auth,
    auto_profile,
    billing,
    billing_webhook,
    catalog,
    discovery,
    health,
    jobs,
    me_match_index,
    onboarding,
    posting_fields,
    procs,
    profile,
    prompts,
    public_stats,
    rescore,
    score,
    settings,
    settings_llm,
    setup,
    stats,
    triage,
    unsubscribe,
    user_data,
    webhooks_resend,
)
from api.routes.admin import build_admin_router
from core.config import get_settings
from core.discovery.periodic import start_lite_scheduler
from core.llm.backends.openrouter import UserApiKeyMissingError
from core.llm.errors import LLMBlockedDuringImpersonationError
from core.observability.auth_log_handler import install as install_auth_log_handler
from core.observability.json_logging import configure_json_logging
from core.observability.sentry import init_sentry

# MT-191 / MT-193: structured JSON logs + Sentry/Glitchtip wiring run
# once at module import — uvicorn boots the api worker by importing
# this module, so doing it here keeps the contract simple. Both calls
# are idempotent, so re-import (CLI tools, tests) is safe.
configure_json_logging()
init_sentry(workload="api")

log = logging.getLogger(__name__)
# T-509: install the auth-flow log shim. Listens on the ``api.routes.auth``
# logger and lifts existing log lines into structured auth_events emits
# without touching the auth-flow code path.
install_auth_log_handler()


async def _run_resend_boot_probe(app: FastAPI, settings_now: object) -> None:
    """MT-904 — Resend account-binding self-check at boot.

    Hits ``GET /domains`` + ``GET /api-keys`` to confirm the configured
    ``from_address`` domain is verified on the account behind
    ``RESEND_API_KEY``. NO-OP when the key is empty (CI / dev-without-
    secrets) so an offline boot stays green. Non-blocking by contract —
    a Resend hiccup during a deploy must not strand the entire API; the
    ``ResendHealth`` snapshot lands on ``app.state.resend_health`` so the
    admin banner can render actionable copy instead.

    Args:
        app: live :class:`FastAPI` instance; the result hangs on
            ``app.state.resend_health``.
        settings_now: resolved :class:`core.config.Settings` (typed as
            ``object`` to dodge the import cycle here — ``settings_now``
            is the same instance the lifespan resolved seconds earlier).
    """
    cfg = getattr(settings_now, "resend", None)
    if cfg is None or not getattr(cfg, "boot_probe_enabled", False):
        return
    try:
        from core.admin.email_client import verify_resend_account

        health = await verify_resend_account(settings_now)  # type: ignore[arg-type]
    except Exception as exc:
        log.warning("resend.health.boot_probe_failed reason=%s", exc)
        return
    # ``app.state`` is a Starlette ``State`` shim; assignment never
    # raises in practice. The ``suppress`` defends against an exotic
    # ASGI host that subclasses ``FastAPI`` and overrides ``state``.
    with suppress(Exception):
        app.state.resend_health = health
    if not health.ok and health.reason != "skipped":
        log.warning(
            "resend.health.degraded reason=%s details=%s",
            health.reason,
            health.details,
        )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """App-level lifespan: cookie-config self-check + supervisor start.

    MT-11: the in-process ``app.state.agent_coordinator`` singleton is
    gone — agent runs live on the RQ ``api-worker`` container, one
    coordinator per job, scoped to the job's lifetime. The
    ``api/supervisor.py`` background tasks remain (auto-pipeline for
    ingest + score) and are unrelated to the agent lifecycle.

    P1-cookie: validate :class:`AuthSettings.cookie_attrs` against the
    live config BEFORE accepting any traffic. A ``__Host-`` prefix
    paired with a Domain attribute, a ``__Host-`` cookie set without
    Secure, or a missing/None SameSite would silently drop every
    session cookie in prod and loop the user back to /login. Bailing
    early here surfaces the misconfig in the boot log instead of in
    customer support tickets.

    MT-598: warm the global Redis cache singleton on entry so the very
    first request doesn't pay the connect round-trip and concurrent
    cold-start callers don't race ``connect()`` (each replacing
    ``self.client`` and leaking the prior). The connect failure is
    logged but does NOT block boot — every helper still does a lazy
    probe and degrades to no-op when Redis is unreachable, matching
    the silent-fail-open semantics of the pre-MT-598 path. ``close()``
    on the way out releases the connection cleanly.

    MT-800 FIX B: when the supervisor is enabled we spin up a registry
    of supervisor tasks AND a watchdog asyncio.Task that polls every
    60s; any supervisor task in ``done()`` state is respawned and a
    ``supervisor.task_dead_restarted name=X age_s=N`` log line fires.
    Without this watchdog a single SQLAlchemy blip during a leader-
    lock attempt killed the supervisor task silently and ingest
    stopped emitting cycles for 5 days (production verified). The
    watchdog is also cancelled cleanly on lifespan shutdown so a
    graceful uvicorn restart still joins.
    """
    import asyncio

    settings_now = get_settings()
    settings_now.auth.validate_runtime()
    # MT-598: eager connect — single, race-free first-touch.
    from core.cache.redis_helper import cache as _redis_cache

    try:
        await _redis_cache.connect()
    except Exception as exc:
        log.warning("redis.lifespan_connect_failed reason=%s", exc)

    # MT-908: anchor fire-and-forget tasks (e.g. the onboarding-finalize
    # ``recompute_user_embedding`` background work) on a strong-reference
    # set so CPython's GC cannot drop them mid-flight, AND so the
    # lifespan teardown can drain them on a graceful redeploy. Pre-fix
    # ``asyncio.create_task(...)`` returned a task with no anchor; on a
    # docker-compose redeploy mid-finalize the recompute was silently
    # cancelled and the user's ``profile_embedding`` stayed NULL forever.
    # The set is a single source of truth — every route that schedules
    # background work should ``app.state.bg_tasks.add(task)`` and tag
    # ``add_done_callback(app.state.bg_tasks.discard)``.
    app.state.bg_tasks = set()

    # MT-904: Resend account-binding self-check. Extracted into a helper
    # so the lifespan body stays under ruff's PLR0912 / PLR0915 caps; the
    # probe is intentionally non-blocking — see ``_run_resend_boot_probe``.
    await _run_resend_boot_probe(app, settings_now)

    # Review n1: profile files written before the trait sanitiser may still
    # hold trait sections on disk. Rewrite those (only those) once per boot;
    # idempotent, counts-only logging, never blocks or fails boot.
    from core.profile.disk_strip import strip_trait_sections_on_disk

    await asyncio.to_thread(strip_trait_sections_on_disk)

    registry: supervisor.SupervisorRegistry | None = None
    watchdog_task: asyncio.Task[None] | None = None
    if supervisor.is_enabled():
        registry = supervisor.start_registry()
        watchdog_task = asyncio.create_task(
            supervisor.watchdog(registry),
            name="supervisor-watchdog",
        )
    # Lite single process: no separate worker runs the periodic table, so
    # the maintenance jobs run here (on by default; see
    # core.discovery.periodic for the opt-out). None outside lite mode.
    periodic_scheduler = start_lite_scheduler()
    try:
        yield
    finally:
        if periodic_scheduler is not None:
            periodic_scheduler.shutdown(wait=False)
        # Stop the watchdog FIRST so it cannot respawn a task we are
        # about to cancel — otherwise teardown races spawn-vs-cancel.
        if watchdog_task is not None:
            watchdog_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await watchdog_task
        if registry is not None:
            await supervisor.stop_all(registry)
        # MT-908: drain in-flight fire-and-forget tasks (e.g. the
        # onboarding-finalize ``recompute_user_embedding`` background
        # work) with a 30 s budget so a graceful redeploy mid-finalize
        # doesn't silently abandon a profile_embedding refresh. Tasks
        # that overrun the budget are cancelled — better a stale
        # embedding than a 5-min-stuck shutdown blocking the next
        # container boot. The drain is best-effort; unexpected raises
        # are logged but never propagate.
        bg_tasks = getattr(app.state, "bg_tasks", None)
        if bg_tasks:
            pending = list(bg_tasks)
            log.info(
                "lifespan.bg_tasks_drain_starting count=%d",
                len(pending),
            )
            try:
                await asyncio.wait_for(
                    asyncio.gather(*pending, return_exceptions=True),
                    timeout=30.0,
                )
            except TimeoutError:
                log.warning(
                    "lifespan.bg_tasks_drain_timeout count=%d — "
                    "cancelling stragglers",
                    sum(1 for t in pending if not t.done()),
                )
                for task in pending:
                    if not task.done():
                        task.cancel()
                # Best-effort wait for cancellation to land.
                with suppress(Exception):
                    await asyncio.gather(*pending, return_exceptions=True)
            except Exception:
                log.exception("lifespan.bg_tasks_drain_failed")
        try:
            await _redis_cache.close()
        except Exception as exc:
            log.debug("redis.lifespan_close_failed reason=%s", exc)


def _cors_origins() -> list[str]:
    """Return the allow-list — public_origin + (optional) dev hosts."""
    cfg = get_settings().web
    origins = [cfg.public_origin]
    if cfg.cors_dev:
        origins.extend(["http://localhost:3000", "http://127.0.0.1:3000"])
    # De-dupe while preserving order.
    seen: set[str] = set()
    unique: list[str] = []
    for origin in origins:
        if origin and origin not in seen:
            seen.add(origin)
            unique.append(origin)
    return unique


def _register_auth_error_handlers(app: FastAPI) -> None:
    """Wire P1-auth error-shape handlers onto *app*.

    These handlers make every auth-flow error path, and a missing user
    model key, emit the documented body contract:

    * :class:`AuthRateLimitedError` -> ``{"detail": str, "retry_after_s": int}``
      with ``Retry-After`` header. The default
      :class:`fastapi.exceptions.HTTPException` handler would nest the
      detail under another ``detail`` key when the exception carries a
      structured payload, which the UI cannot read without knowing the
      backend internals.
    * :class:`RequestValidationError` on ``/auth/login`` -> 422 with
      ``{"detail": "That doesn't look like an email."}`` when the
      offending field is ``email``. Other 422s on other routes keep
      FastAPI's default body to avoid leaking the friendly auth copy
      onto unrelated paths.
    * :class:`UserApiKeyMissingError` -> 400 with
      ``{"detail": {"kind": "llm_key_missing", "detail": str}}`` when a
      language-model call is made for a user with no key on file.
    * :class:`LLMBlockedDuringImpersonationError` -> 403 with
      ``{"detail": {"kind": "llm_blocked_during_impersonation", ...}}``
      when a model call is attempted while an admin impersonates the user.

    Args:
        app: The :class:`FastAPI` instance under construction.
    """

    async def _rate_limited(
        _request: Request,
        exc: AuthRateLimitedError,
    ) -> JSONResponse:
        body = {
            "detail": str(exc.detail),
            "retry_after_s": exc.retry_after_s,
        }
        # Mirror ``Retry-After`` so non-XHR clients (curl, fetch with
        # default retry policy, generic SDKs) see the same hint as the
        # JSON body. The exception already carries the header; copy it
        # over so a future refactor that drops the constructor header
        # still emits a correct response.
        headers = dict(exc.headers or {})
        headers.setdefault("Retry-After", str(exc.retry_after_s))
        return JSONResponse(
            body,
            status_code=exc.status_code,
            headers=headers,
        )

    async def _validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        # Only reshape ``/auth/login`` payload errors so we don't bleed
        # the friendly copy across the rest of the API. All other
        # 422 responses keep FastAPI's structured body.
        is_login = request.url.path.endswith("/auth/login")
        if is_login:
            offenders = {tuple(err.get("loc", ())): err for err in exc.errors()}
            email_err = next(
                (err for loc, err in offenders.items() if "email" in loc),
                None,
            )
            if email_err is not None:
                return JSONResponse(
                    {"detail": "That doesn't look like an email."},
                    status_code=422,
                )
        # Fallback: mirror FastAPI's default body shape for unrelated
        # validation errors. Keeps existing tests on other routes
        # untouched.
        return JSONResponse(
            {"detail": exc.errors()},
            status_code=422,
        )

    async def _user_api_key_missing(
        _request: Request,
        exc: UserApiKeyMissingError,
    ) -> JSONResponse:
        # An LLM call was made for a user with no model-provider key on
        # file. The operator key is never used in its place, so tell the
        # user what to do instead of answering with a bare 500.
        return JSONResponse(
            {"detail": {"kind": "llm_key_missing", "detail": str(exc)}},
            status_code=400,
        )

    app.add_exception_handler(AuthRateLimitedError, _rate_limited)
    app.add_exception_handler(RequestValidationError, _validation_error)
    async def _llm_blocked_during_impersonation(
        _request: Request,
        exc: LLMBlockedDuringImpersonationError,
    ) -> JSONResponse:
        # A model call would run on the impersonated user's own key, or an
        # admin tool would start model work on another user's key
        # (``LLMBlockedForAdminToolError``, a subclass with its own kind).
        return JSONResponse(
            {
                "detail": {
                    "kind": exc.kind,
                    "detail": str(exc),
                }
            },
            status_code=403,
        )

    app.add_exception_handler(UserApiKeyMissingError, _user_api_key_missing)
    app.add_exception_handler(
        LLMBlockedDuringImpersonationError,
        _llm_blocked_during_impersonation,
    )


def create_app(*, api_mounted: bool = False) -> FastAPI:
    """Construct the FastAPI app with CORS + auth-gated routers.

    ``api_mounted=False`` (default) is the root layout: every route at the
    root, ``/api/local-models/*`` included. ``api_mounted=True`` builds the
    API for the single image (:mod:`api.single`), which mounts it under
    ``/api``: routes that carry their own ``/api`` prefix in the root layout
    are included without it so they resolve once (``/api/local-models/*``,
    never ``/api/api/...``), and ``/`` is left to the mounting app.
    """
    app = FastAPI(
        title="HireEx API",
        version="2026.04.21",
        docs_url="/docs",
        redoc_url=None,
        lifespan=lifespan,
    )
    _register_auth_error_handlers(app)
    # Order matters: Starlette applies middleware in reverse of the
    # ``add_middleware`` order, so the LAST ``add_middleware`` call runs
    # FIRST on incoming requests. We want CORS to run outermost so that:
    #   1. OPTIONS preflight is answered BEFORE rate-limiting logic.
    #   2. Rate-limit 429 responses (and any other middleware-synthesized
    #      responses) still ship ``Access-Control-Allow-Origin`` headers.
    # That means RateLimiter is added FIRST (innermost), CORS LAST (outermost).
    # 600/min (10/s avg) is the headroom for a single dashboard doing
    # background polling of /procs (every 5s), /jobs (every 30s), stats
    # + facets on mount, plus bursty bulk mutations on user input.
    # T-509: AuthTraceMiddleware is added FIRST so it runs INNERMOST
    # (Starlette applies middleware in reverse-add order on incoming
    # traffic). It only acts on ``/auth/login`` and ``/auth/callback``
    # — every other path is a no-op. Innermost placement guarantees
    # the auth-flow contextvar is set right before the route runs, so
    # log lines emitted inside the route inherit ``auth_trace_id``
    # without the auth-flow code knowing about the middleware.
    app.add_middleware(AuthTraceMiddleware)
    app.add_middleware(
        RateLimiterMiddleware,
        per_minute=600,
        # Middleware sees the full path, mount prefix included.
        exempt_prefixes=("/api/procs/",) if api_mounted else ("/procs/",),
    )
    # MT-192: trace-id middleware sits between rate-limiter (innermost)
    # and CORS (outermost) — every log line emitted by the rate-limiter
    # or the route handlers picks up the contextvar, while CORS preflight
    # OPTIONS still runs first as before.
    app.add_middleware(TraceIdMiddleware)
    # MT-186: explicit allow-lists. Wildcards (``["*"]``) work today only
    # because Starlette echoes the request's actual methods/headers, but
    # they survive refactors as a *policy statement* — the moment a future
    # ``allow_origins=["*"]`` typo escapes review (``cors_dev`` shortcut,
    # debug branch), wildcards on credentialed CORS become an account-
    # takeover primitive. Pin to the four verbs + five headers Starlette
    # actually honours; align with Caddy's Caddyfile.fragment.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Request-ID",
            "X-CSRF-Token",
            "Accept-Language",
        ],
        expose_headers=[
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "X-RateLimit-Reset",
            # T-509: expose the auth-flow trace id so the browser's
            # network panel + the support team can grep one id from
            # request to API logs without backend access.
            "x-auth-trace-id",
        ],
    )
    # Review round 2: Host allowlist (DNS rebinding), added last so it runs
    # outermost and a refused request reaches nothing else.
    app.add_middleware(HostAllowlistMiddleware)

    # Public routers — no auth dep. ``/healthz`` is liveness;
    # ``/auth/login`` + ``/auth/callback`` bootstrap the session.
    # ``/webhooks/billing`` is HMAC-authenticated by the provider — no
    # cookie/header dep, and mounted before the auth middleware so
    # signature verification keeps the raw body intact.
    # MT-25: ``/public/stats/*`` is marketing-facing, no-auth, cached 1 h.
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(billing_webhook.router)
    # MT-947 Phase 2: provider-agnostic webhook router. Mounted next to
    # the legacy LS-only ``/webhooks/billing`` so Phase 4's call-site
    # sweep can retire the latter without churning the public mount
    # order. No auth dep — the adapter's signature check IS the auth.
    from api.routes.billing import webhook_router as _billing_webhook_router

    app.include_router(_billing_webhook_router)
    app.include_router(public_stats.router)
    # MT-160: RFC 8058 one-click unsubscribe — public, token-authenticated.
    app.include_router(unsubscribe.router)
    # One-click calm notification email stop — public, HMAC token authenticated.
    app.include_router(alerts.public_router)
    # MT-631: Resend delivery-event webhook — public, Svix-HMAC authenticated.
    # Must be mounted BEFORE any middleware that consumes the raw body so
    # signature verification operates on the exact bytes Resend sent.
    # Not in the single image: it serves one loopback-only user, which an
    # email provider's webhook cannot reach.
    if not api_mounted:
        app.include_router(webhooks_resend.router)

    # Authenticated routers — every formerly-public surface now requires
    # a valid ``hireex-session`` cookie or ``Authorization: Bearer …``
    # header. MT-04 added ``score`` (POST /score/run) which is gated the
    # same way; MT-08 will narrow gates further (per-plan).
    auth_dep = [Depends(get_current_user)]
    app.include_router(jobs.router, dependencies=auth_dep)
    app.include_router(settings.router, dependencies=auth_dep)
    app.include_router(settings_llm.router, dependencies=auth_dep)
    # ``/api/local-models/*`` in both layouts: the single image's mount
    # supplies the "/api" prefix itself.
    app.include_router(
        settings_llm.local_models_router,
        prefix="" if api_mounted else "/api",
        dependencies=auth_dep,
    )
    app.include_router(setup.router, dependencies=auth_dep)
    app.include_router(prompts.router, dependencies=auth_dep)
    app.include_router(rescore.router, dependencies=auth_dep)
    app.include_router(score.router, dependencies=auth_dep)
    app.include_router(procs.router, dependencies=auth_dep)
    app.include_router(profile.router, dependencies=auth_dep)
    app.include_router(catalog.router, dependencies=auth_dep)
    app.include_router(auto_profile.router, dependencies=auth_dep)
    app.include_router(stats.router, dependencies=auth_dep)
    app.include_router(onboarding.router, dependencies=auth_dep)
    # MT-803: user-visible ingest health pill + self-trigger refresh.
    app.include_router(triage.router, dependencies=auth_dep)
    # Discovery-agent runs: start, stop, status, history, events, schedule.
    app.include_router(discovery.router, dependencies=auth_dep)
    # Calm opt-in notifications: preferences, in-app list, mark done.
    app.include_router(alerts.router, dependencies=auth_dep)
    # Posting text structuring into backend fields with verbatim evidence.
    app.include_router(posting_fields.router, dependencies=auth_dep)
    # MT-09: ``/billing/checkout`` + ``/billing/portal`` are user-scoped.
    # The webhook router is mounted above (public — HMAC-authenticated).
    app.include_router(billing.router, dependencies=auth_dep)
    # MT-25: ``/me/match_index`` — rolling Match Index for the current user.
    app.include_router(me_match_index.router, dependencies=auth_dep)
    # User data export, full deletion, preferences, and fit feedback.
    app.include_router(user_data.router, dependencies=auth_dep)
    # MT-19: ``/admin/*`` — six tabs gated by ``require_admin``. The
    # mode-toggle + destructive endpoints add an inner
    # ``Depends(require_ultra_admin)`` per-route.
    app.include_router(
        build_admin_router(),
        dependencies=[Depends(require_admin)],
    )
    # ``/``: the bundled web build when present, else a pointer to
    # ``/setup/status``. Last, so every API path keeps priority. Under the
    # single image's mount, ``/`` belongs to the mounting app.
    if not api_mounted:
        setup.mount_root(app)
    return app


app = create_app()


# MT-904: ``build_app`` alias kept for boot-time verification scripts /
# integration tests that import the factory by the canonical "build"
# name. Mirrors :func:`create_app` exactly — no behaviour change.
def build_app() -> FastAPI:
    """Return a fresh :class:`FastAPI` app (alias of :func:`create_app`)."""
    return create_app()
