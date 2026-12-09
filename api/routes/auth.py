"""Magic-link auth routes + session probe + logout (MT-02 + MT-08 + MT-19 + MT-21).

MT-370 (P0, 2026-04-27 prod auth outage): the magic-link send path
crashed with ``UnicodeEncodeError: 'ascii' codec can't encode characters
in position 0-3`` on every login from a non-ASCII locale. Root cause:
``_send_gotrue_otp`` shipped the localised subject string AS an HTTP
header value (``x-hireex-subject``); httpx normalises header values to
ASCII (``_normalize_header_value`` -> ``str.encode("ascii")``) and
crashes synchronously inside ``build_request`` BEFORE the GoTrue POST
is ever attempted. Hebrew / Russian / accented-Polish subjects all hit
the path. The fix drops that header (it had no consumer — GoTrue v2.151
ignores ``data.subject`` for templating, and there is no Caddy header
hook reading it today) AND keeps the subject in the JSON body where
UTF-8 is the wire encoding. A defensive ``ascii`` whitelist on the
locale tag prevents the same bug recurring on a locale-string typo.

The same patch shores up the diagnostics that hid the failure for
weeks: a structured ``auth.login.gotrue_call status=… email_h=…
trace_id=…`` line lands on every attempt, the 429 ``over_email_send``
GoTrue cooldown surfaces as a real 429 (not a misleading 502), and a
60 s exponential-backoff retry covers the GoTrue 5xx / connection-reset
window so a single SMTP blip no longer ghosts a real recipient.

MT-385 (P0, 2026-04-26 enterprise URL-scanner token burn): the
Continue-button gate now layers a JS-closure state, pointer-event
interaction marker, click-dwell timing gate, and User-Agent
fingerprint widening on top of the existing MT-66 double-submit
cookie. See the ``# DEFENSES:`` block above ``_CALLBACK_HTML`` for
the full failure-mode matrix. The no-JS fallback stays intact so a
real visitor with JavaScript disabled can still finish the flow;
the timing gate only engages when JS markers OR a known-scanner UA
appear on the POST. Any failure that fits a scanner-shape pattern
emits a structured ``auth.callback.via_scanner reason=… ua=…`` line
so an operator can confirm the gate fired in production.

MT-62 + MT-66 + MT-68 (auth bughunt residual):

* The cookie ``Secure`` flag auto-flips OFF when the callback request
  arrived over ``http://`` AND no cookie domain is configured (i.e.
  developer-laptop ``localhost`` in compose-less ``make dev``). Browsers
  silently drop ``Secure`` cookies on ``http://`` origins; without the
  flip the user lands a session cookie that the browser instantly
  discards and the next ``/auth/session`` probe loops back to ``/login``.
  Production is unchanged because ``cookie_domain`` is set there.
* The GET → POST callback handoff is now CSRF-protected via a
  short-lived ``__hx_state`` double-submit cookie that the GET sets and
  the POST verifies. Without the cookie or with a mismatched form field
  the POST returns 403 ``invalid_state``. The token + type values are
  HTML-escaped before substitution into the form action so a payload
  containing ``"<>`` cannot reflect XSS into the rendered page.
* The ``next`` deep-link survives the entire chain: ``LoginIn`` accepts
  it, ``_send_gotrue_otp`` forwards it as ``redirect_to`` so GoTrue
  bakes it into the email link, the GET preserves it in the form
  action, and the POST honours it (with ``SAFE_NEXT`` validation) on
  the final RedirectResponse instead of always landing on
  ``/onboarding``.

``POST /auth/login`` is the gated entry point. MT-19 layers three
branches on top of the original GoTrue passthrough:

1. **Ultra-admin allowlist** (``Settings.admin.ultra_admins`` — pinned
   in env, NOT a DB row). Match → straight GoTrue ``/otp`` send + flip
   ``users.is_admin`` and ``users.is_ultra_admin`` on the row. The
   allowlist is the authoritative source; the DB column is a
   convenience mirror so ``require_ultra_admin`` short-circuits.
2. **Live mode** (``app_settings.mode == 'live'`` or env override) OR
   the email is already in ``approved_invitations`` — straight GoTrue
   ``/otp`` send. The visitor sees the "check your inbox" UI.
3. **Preflight + unknown email** — UPSERT a ``pending_invitations`` row
   (partial-unique on ``(email) WHERE status='pending'`` blocks dupes)
   and send a "we'll be in touch" email via Resend. The HTTP response
   is 202 with the same neutral payload the live flow returns — the
   visitor never learns which branch fired (anti-enumeration).

``GET /auth/callback`` validates the magic-link against GoTrue's
``/verify``, sets the HttpOnly ``hireex-session`` cookie, and redirects
the browser to the onboarding entry point.

``GET /auth/session`` (MT-08) is the read-only session probe the
``web/src/app/api/auth/me/route.ts`` Next proxy targets — returns
``{user_id, email, plan_tier, plan_renews_at, caps_remaining}`` so the
``usePlan()`` hook can render gating decisions on first paint without
flashing disabled-then-enabled.

``POST /auth/logout`` (MT-21) is the server-side counterpart to the
frontend cookie-clear: it parses the JWT (cookie or bearer header),
flips ``user_sessions.revoked_at`` for that ``jti``, and clears the
HttpOnly cookie on the response. Idempotent — a double-click or a
cleared-cookie repeat returns 204 just the same. Until this route
landed a stolen session cookie was usable until ``exp`` (7 days) even
after the user "logged out" in the browser.

The bootstrap + logout endpoints stay public (no ``get_current_user``
dep) — they are the session-bootstrap / -teardown paths. ``GET
/auth/session`` requires a valid ``hireex-session`` cookie or
``Authorization: Bearer …`` header. The rate-limiter dep on ``/login``
keys on the lower-cased email so case variations cannot bypass the
5/h cap.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
import html
import logging
import re
import secrets
import time
from typing import Annotated, Any
from urllib.parse import quote as _url_quote

from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    Form,
    Header,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.responses import RedirectResponse
import httpx
from jose import JWTError, jwt
from pydantic import BaseModel, EmailStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import extract_token, get_current_user
from api.middleware.rate_limiter import (
    AuthRateLimitedError,
    per_email_limiter,
    per_ip_login_limiter,
)
from core.admin import (
    get_mode,
    is_email_approved,
    is_ultra_admin_email,
    render_branded_email,
    send_email,
    upsert_pending,
)
from core.auth.sessions import revoke_session
from core.billing.caps import get_today
from core.billing.features import FEATURES, resolve_cap_metric
from core.billing.plans import Plan
from core.cache.redis_helper import cache as _redis_cache
from core.config import Settings, get_settings
from core.db.models import User
from core.i18n import locale_from_request, t as i18n_t
from core.llm.safe_log import hash_email, redact
from core.observability import get_trace_id

logger = logging.getLogger(__name__)

# MT-370: header-safe locale whitelist. If the resolver hands us a
# value with non-ASCII bytes (typo in the cookie, malicious header) we
# fall back to "en" before forwarding to GoTrue. httpx encodes header
# values as ASCII by default; one stray non-ASCII char crashes the
# whole login path. The whitelist is the same set we ship e-mail
# strings for; new locales must be added here AND under
# ``core/i18n/catalogs/`` in the same patch.
# MT-237 follow-up: ES/PL dropped from the supported set.
_HEADER_SAFE_LOCALES: frozenset[str] = frozenset(
    {
        "en",
        "he",
        "ru",
    }
)

# MT-370: GoTrue 5xx + connection-reset retry budget. Caller-side
# 60 s ceiling keeps the worst-case POST under the rate-limiter's
# implicit timeout. Backoff schedule: 1 s -> 4 s -> 16 s -> stop, so
# three attempts sit comfortably inside the budget on a clean retry
# round. 4xx is NOT retried — it is a real auth-side failure (rate
# limit, malformed payload, banned email, etc.).
_GOTRUE_RETRY_BACKOFF_S: tuple[float, ...] = (1.0, 4.0, 16.0)

router = APIRouter(prefix="/auth", tags=["auth"])

# The set of base metrics surfaced on ``/auth/session``. Each is
# tier-resolved against the caller's plan so the client sees the
# *effective* remaining cap without re-implementing widening rules.
# The list is the consumed-by-route set: rescore (score.run / rescore),
# ingest (ingest.run), agent.start, query.create — see also
# ``api/deps/plans.py`` and the matrix at ``core/billing/features.py``.
_SESSION_CAP_METRICS: tuple[str, ...] = (
    "score.rescore",
    "ingest.run",
    "agent.start",
    "query.create",
)

# MT-66 — short-lived double-submit token for the GET → POST callback
# handoff. Set on GET, verified on POST, deleted on consume. Lifetime
# matches the GoTrue magic-link TTL ceiling (10 min) so a slow user is
# not stranded but a captured cookie cannot replay forever.
#
# MT-385: the cookie value carries ``"<state>.<issued_ms>"`` so the
# POST handler can compute click-dwell without a second cookie. Both
# halves are HttpOnly and server-controlled, so no HMAC is needed —
# a tampered cookie either fails the double-submit (state half) or
# parses cleanly because we re-issued it ourselves.
_CALLBACK_STATE_COOKIE: str = "__hx_state"
_CALLBACK_STATE_MAX_AGE_S: int = 600

# MT-385 — anti-prefetch dwell thresholds for the Continue gate.
# Enterprise URL scanners (SafeLinks, Proofpoint URL Defense, Mimecast
# URL Protect, Bitdefender, Cisco Talos) follow rewritten links inside
# JS-enabled headless sandboxes and click visible buttons within
# 30-150 ms — they are racing a queue of millions of links. Real
# humans, even very fast ones (Apple touch-to-submit, Gmail in-app
# WebView with prefilled cookies, double-tap-Enter on desktop), need
# at least ~200 ms to perceive the rendered page and dispatch the
# pointerdown. MT-385 follow-up (2026-04-27 P0): we loosened the JS
# threshold from 600 ms → 200 ms after a wave of false-positives
# stranded real users with the "We couldn't finish that" copy. The
# 200 ms floor still catches every documented scanner (SafeLinks
# headless median ~80 ms, Proofpoint ~120 ms) while keeping the
# fast-but-real human path open. The no-JS scanner path (rare; some
# Talos / Mimecast probes ship with JS off) is gated only when the
# User-Agent matches the known-scanner fingerprint — a no-JS human
# keeps the legacy MT-66 path with no timing check.
_MIN_DWELL_MS_JS: int = 200
_MIN_DWELL_MS_NOJS: int = 1500

# MT-385 — User-Agent fingerprint for known enterprise URL scanners.
# Matched substring-insensitive against the POST request UA. The list
# is intentionally permissive: a false-positive forces the user to
# re-click after 1.5 s (annoying, not broken), a false-negative just
# means the JS-path defences carry the load.
_SCANNER_UA_FINGERPRINTS: tuple[str, ...] = (
    "safelinks",  # Microsoft 365 SafeLinks
    "microsoftpreview",  # Microsoft Defender link preview
    "proofpoint",  # Proofpoint URL Defense / TAP
    "urldefense",  # Proofpoint URL Defense crawler
    "mimecast",  # Mimecast URL Protect
    "bitdefender",  # Bitdefender URL scanner
    "talos",  # Cisco Talos / Email Security
    "ironport",  # Cisco IronPort ESA
    "barracuda",  # Barracuda Sentinel
    "trendmicro",  # Trend Micro Email Security
    "fireeye",  # FireEye / Trellix EX
    "sophos",  # Sophos Email
    "fortimail",  # Fortinet FortiMail
    "symantec",  # Symantec / Broadcom Email Security
    "mxtoolbox",  # MXToolBox link probe
    "linkpreview",  # generic link-preview crawlers
    "headlesschrome",  # naked Puppeteer / Playwright
    "phantomjs",  # legacy headless
)

# MT-68 — same shape the edge ``web/middleware.ts`` uses for its
# ``next`` validation. Refuses anything that escapes the host (``//evil``,
# scheme-prefixed URLs) so a malicious crafted link cannot pivot
# verified users off-site.
_SAFE_NEXT = re.compile(r"^/[^/\\]")


def _looks_like_scanner_ua(user_agent: str | None) -> bool:
    """Return ``True`` when *user_agent* matches a known scanner pattern.

    Args:
        user_agent: Raw ``User-Agent`` header value (may be ``None``).

    Returns:
        ``True`` when one of :data:`_SCANNER_UA_FINGERPRINTS` appears
        as a substring (case-insensitive). The list is informative,
        not authoritative — JS-path defences are the actual gate; this
        only widens the timing check onto the no-JS fallback when the
        UA itself betrays the bot.
    """
    if not user_agent:
        return False
    needle = user_agent.lower()
    return any(token in needle for token in _SCANNER_UA_FINGERPRINTS)


def _split_state_cookie(raw: str | None) -> tuple[str | None, int | None]:
    """Split ``"<state>.<issued_ms>"`` cookie value, tolerating legacy.

    Args:
        raw: Cookie value sent by the browser. ``None`` when absent.

    Returns:
        Tuple ``(state, issued_ms)``. Either may be ``None`` when the
        cookie is missing or malformed; legacy cookies (state-only,
        no dot) round-trip with ``issued_ms=None`` so a mid-deploy
        request stamped before this commit still passes the double-
        submit check (the timing gate simply does not engage).
    """
    if not raw:
        return (None, None)
    if "." not in raw:
        return (raw, None)
    state_part, _, ts_part = raw.partition(".")
    try:
        return (state_part, int(ts_part))
    except ValueError:
        return (state_part, None)


# ---------------------------------------------------------------------------
# P1-auth — user-facing error copy.
#
# Every visible failure path on the auth surface lands the same body
# shape: ``{"detail": "<friendly sentence>", ...}`` with optional
# context keys (e.g. ``retry_after_s`` on 429). The copy lives next to
# the route so an operator editing the message lands one diff and the
# tests cover the contract; the UI mirrors the same strings under
# ``web/messages/<locale>/app.json::login.error_*`` so a translation
# lands without a backend deploy.
#
# DO NOT echo backend internals (GoTrue body, IP, mailbox status). The
# copy is intentionally vague on which gate fired so an enumerator
# learns nothing from a failed POST.
# ---------------------------------------------------------------------------

_AUTH_COPY_INVALID_EMAIL: str = "That doesn't look like an email."
_AUTH_COPY_GOTRUE_DOWN: str = (
    "We're having trouble sending mail. Try again in a minute."
)
_AUTH_COPY_DB_DOWN: str = "Service warming up — try again."
_AUTH_COPY_LINK_BAD: str = "Invalid or expired link."
_AUTH_COPY_STATE_BAD: str = "Try the link from the same browser."
_AUTH_COPY_CALLBACK_TYPE: str = "Unsupported callback type."


def _safe_next(raw: str | None) -> str | None:
    """Return ``raw`` when it parses as a same-origin path, else ``None``.

    Args:
        raw: Candidate ``next`` value lifted off the wire (query string,
            form body, JSON payload).

    Returns:
        The validated path, or ``None`` for empty / malformed / off-host
        inputs. Centralised so every entry point shares one rule and a
        future tightening lands in one file.
    """
    if not raw:
        return None
    candidate = raw.strip()
    if not _SAFE_NEXT.match(candidate):
        return None
    return candidate


def _resolve_cookie_secure(request: Request, cfg: Any) -> bool:
    """Return the effective ``secure`` flag for an outgoing session cookie.

    MT-62: browsers reject ``Secure``-flagged cookies on ``http://``
    origins. Local ``make dev`` runs without ``cookie_domain`` set and
    uses HTTP — keeping ``cookie_secure=True`` ships a cookie the
    browser silently drops, the next request has no session, and the
    user lands in an infinite ``/login`` redirect loop. We auto-flip OFF
    only when *both* signals say "this is dev": the request URL scheme
    is ``http`` AND no cookie domain is configured. A deployment that
    sets a cookie domain (e.g. ``.example.com``) never hits the flip.
    """
    if not cfg.cookie_secure:
        return False
    if cfg.cookie_domain:
        return True
    return request.url.scheme != "http"


class LoginIn(BaseModel):
    """Body of ``POST /auth/login`` — email + optional ``next`` and ``invite_token``.

    MT-68: ``next`` is the path to land on after the magic link is
    consumed. Validated through :func:`_safe_next` before forwarding to
    GoTrue so a hostile redirect cannot pivot the verified session
    off-site.
    """

    email: EmailStr
    next: str | None = None
    invite_token: str | None = None


class AcceptInviteIn(BaseModel):
    """Body of ``POST /auth/invite/accept``."""

    token: str
    next: str | None = None
    send_magic_link: bool = True


def _safe_locale_header(locale: str) -> str:
    """Return ``locale`` if header-safe, else ``"en"`` (MT-370).

    httpx encodes outgoing header values as ASCII; a stray non-ASCII
    glyph crashes ``build_request`` synchronously. The whitelist mirrors
    the locales we ship UI strings for. Anything else falls back to
    English so the send path stays open even on a bad cookie value.
    """
    if not locale:
        return "en"
    candidate = locale.strip().lower()
    if candidate in _HEADER_SAFE_LOCALES and candidate.isascii():
        return candidate
    return "en"


# MT-906: GoTrue's documented default cooldown for ``over_email_send``.
# Used as the body-field fallback when the upstream ``Retry-After``
# header is absent (early v2.151 builds; certain SMTP back-ends echo a
# bare 429 with no header). Aligns with the same default GoTrue itself
# would honour on the next request, so the user-visible countdown is
# accurate even without an explicit hint.
_GOTRUE_DEFAULT_COOLDOWN_S: int = 60


def _parse_gotrue_retry_after(raw: str | None) -> int:
    """Return the GoTrue cooldown in seconds (MT-906).

    ``Retry-After`` per RFC 7231 §7.1.3 may be either an integer count
    of seconds OR an HTTP-date. httpx normalises neither — the upstream
    value is forwarded verbatim. We accept both shapes and fall back to
    :data:`_GOTRUE_DEFAULT_COOLDOWN_S` when the header is missing or
    unparseable so the JSON body always carries an actionable
    ``retry_after_s`` field for the frontend's countdown copy.

    Args:
        raw: Raw ``Retry-After`` header value; may be ``None``.

    Returns:
        Positive integer seconds; never zero (the
        :class:`AuthRateLimitedError` constructor floors to 1 anyway).
    """
    if not raw:
        return _GOTRUE_DEFAULT_COOLDOWN_S
    candidate = raw.strip()
    if not candidate:
        return _GOTRUE_DEFAULT_COOLDOWN_S
    # Numeric-seconds branch — the common case GoTrue emits.
    if candidate.isdigit():
        try:
            return max(1, int(candidate))
        except ValueError:
            return _GOTRUE_DEFAULT_COOLDOWN_S
    # HTTP-date branch — RFC 7231 §7.1.1.1; ``email.utils.parsedate_to_datetime``
    # handles every conformant variant the spec lists (IMF-fixdate,
    # obs-date, asctime). On parse failure, fall back to the default —
    # silently swallowing the bad header is preferable to crashing the
    # 429 path on a malformed upstream.
    try:
        from email.utils import parsedate_to_datetime

        target = parsedate_to_datetime(candidate)
    except (TypeError, ValueError):
        return _GOTRUE_DEFAULT_COOLDOWN_S
    # Defensive None-guard kept even though the typeshed annotation
    # excludes it — older CPython builds returned ``None`` on bad input
    # and a future stdlib change cannot be allowed to crash the 429
    # path.
    if target is None:
        return _GOTRUE_DEFAULT_COOLDOWN_S  # type: ignore[unreachable]
    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    delta = (target - datetime.now(UTC)).total_seconds()
    if delta <= 0:
        return _GOTRUE_DEFAULT_COOLDOWN_S
    return max(1, int(delta))


def _gotrue_client_ip(request: Request) -> str | None:
    """Best-effort visitor IP for forwarding to GoTrue (MT-636).

    Honours ``X-Forwarded-For`` (left-most hop) when present so the
    value behind Caddy is the real visitor, not the proxy itself.
    Falls back to ``request.client.host``. ``None`` when neither is
    available — a brand-new TestClient request, or a connection that
    arrived without ``--proxy-headers`` AND without an XFF chain.

    Mirrors :func:`api.deps.auth._client_ip` deliberately — keeping the
    helper local sidesteps an import cycle with ``api.deps.auth`` (which
    pulls ``api.routes.auth`` for the cookie helpers).
    """
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        first = fwd.split(",", 1)[0].strip()
        if first:
            return first
    client = request.client
    return client.host if client else None


async def _send_gotrue_otp(
    settings: Settings,
    email: str,
    locale: str,
    *,
    subject_key: str,
    body_key: str,
    next_path: str | None = None,
    request: Request | None = None,
) -> None:
    """POST GoTrue's ``/otp`` endpoint with a localised template hint.

    The ``data`` payload is stored as ``raw_user_meta_data`` on GoTrue's
    ``auth.users`` row (see GoTrue v2.151.0 ``OtpParams.Data``). It does
    NOT alter the email subject/body — those load from
    ``GOTRUE_MAILER_TEMPLATES_*`` on disk — but the locale tag survives
    on the user row for downstream personalisation.

    ``apikey`` is forwarded only when ``HIREEX_AUTH__GOTRUE_ANON_KEY`` is
    set — the standalone GoTrue v2.151.0 sidecar in our compose does
    not require it for ``/otp`` (no JWT middleware on this route).

    MT-61 (close-enough partial): the localised subject is resolved with
    a documented fallback chain — ``subject_key`` first, then the
    canonical ``magic_link_subject`` slot from
    ``core/i18n/catalogs/<locale>/email.json``, then the EN sibling. The
    resolved value is forwarded ONLY through ``data.subject`` in the
    JSON body (lands on the user row for audit). GoTrue v2.151 itself
    ignores ``data.subject`` for templating; the inbox subject will
    keep matching ``GOTRUE_MAILER_SUBJECTS_*`` until MT-271 lands.

    MT-370: the previous revision also forwarded the subject via an
    ``x-hireex-subject`` header. httpx encodes header values as ASCII
    by default; a Hebrew / Russian / accented-Polish subject crashed
    the entire request build with ``UnicodeEncodeError`` BEFORE the POST
    left the API container, returning 500 to the visitor. The header
    had no consumer (no Caddy rewrite, no GoTrue hook reads it), so the
    fix is to drop it — the JSON body is UTF-8 by contract and survives
    every locale. The locale tag is whitelisted by
    :func:`_safe_locale_header` so a future locale-string typo cannot
    re-introduce the same crash.

    Retry policy (MT-370): GoTrue / Resend SMTP transients (5xx, network
    reset, DNS hiccup) replay with exponential backoff up to a 60 s
    budget (1 s + 4 s + 16 s = 21 s of sleep + ~3 RTTs). 4xx errors do
    NOT retry — they are real auth-side failures (rate limit, malformed
    payload, banned email).

    Raises:
        AuthRateLimitedError(429): GoTrue per-email cooldown active
            (MT-906). Carries ``retry_after_s`` in the body AND the
            ``Retry-After`` header so the frontend's "Try again in N
            minutes" copy renders identically to the local limiter's
            429. Falls back to :data:`_GOTRUE_DEFAULT_COOLDOWN_S` when
            GoTrue omits the header.
        HTTPException(400): GoTrue rejected the payload as malformed.
        HTTPException(502): exhausted the retry budget on a 5xx /
            transport error, or any other unexpected failure.
    """
    cfg = settings.auth
    # MT-61: resolve subject via the requested key first; if i18n_t
    # echoes the key back (catalog miss) fall back to the canonical
    # ``magic_link_subject`` slot from
    # ``core/i18n/catalogs/<locale>/email.json``. ``i18n_t`` itself
    # cascades to EN, and the catalog loader guarantees
    # ``magic_link_subject`` in every locale.
    subject = i18n_t(locale, subject_key)
    if subject == subject_key:
        subject = i18n_t(locale, "magic_link_subject")
    body_intro = i18n_t(locale, body_key)
    # MT-370: locale ride-along on a header is safe ONLY when the value
    # is ASCII-clean. The whitelist guarantees that without forcing the
    # caller to know the rule. The localised ``subject`` stays in the
    # JSON body where UTF-8 is the wire encoding — the previous
    # ``x-hireex-subject`` header crashed httpx on Hebrew / Russian /
    # accented-Polish strings.
    safe_locale = _safe_locale_header(locale)
    headers: dict[str, str] = {"x-hireex-locale": safe_locale}
    if cfg.gotrue_anon_key:
        headers["apikey"] = cfg.gotrue_anon_key
    # MT-636: surface the visitor's real IP to GoTrue so the per-IP
    # rate-limit bucket isolates real users instead of pooling every
    # caller behind the api container's docker-network IP. GoTrue's
    # middleware honours ``X-Forwarded-For`` when
    # ``GOTRUE_RATE_LIMIT_HEADER=X-Forwarded-For`` is set in compose.
    # Without that env var the value here is harmless (GoTrue ignores
    # unknown headers); with it, the 200/h cap is per-real-client.
    if request is not None:
        client_ip = _gotrue_client_ip(request)
        if client_ip:
            headers["x-forwarded-for"] = client_ip
    body: dict[str, Any] = {
        "email": email,
        "create_user": True,
        "data": {
            "locale": safe_locale,
            "subject": subject,
            "body_intro": body_intro,
        },
    }
    # MT-68: forward ``next`` to GoTrue's ``redirect_to`` so the email
    # link's ``{{ .ConfirmationURL }}`` carries the deep-link through
    # the entire round-trip. Validated by ``_safe_next`` upstream so a
    # hostile path can't make it this far.
    if next_path:
        public_origin = settings.web.public_origin.rstrip("/")
        body["redirect_to"] = f"{public_origin}{next_path}"
    email_h = hash_email(email)
    trace_id = get_trace_id() or "-"
    last_status = 0
    last_err: Exception | None = None
    # MT-370: 0.0 sentinel = first attempt has no preceding sleep; the
    # rest of the schedule rides the exponential backoff. 4xx is
    # terminal — surface upstream status faithfully so the frontend
    # renders an honest error rather than the misleading 502 the
    # previous revision emitted on a 429 cooldown.
    for attempt, sleep_s in enumerate((0.0, *_GOTRUE_RETRY_BACKOFF_S)):
        if sleep_s:
            await asyncio.sleep(sleep_s)
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    f"{cfg.gotrue_url}/otp",
                    json=body,
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            last_err = exc
            logger.warning(
                "auth.login.gotrue_call status=transport email_h=%s "
                "trace_id=%s attempt=%d err=%s",
                email_h,
                trace_id,
                attempt,
                exc,
            )
            continue
        last_status = resp.status_code
        if resp.status_code < 400:
            logger.info(
                "auth.login.gotrue_call status=%s email_h=%s trace_id=%s attempt=%d",
                resp.status_code,
                email_h,
                trace_id,
                attempt,
            )
            return
        if resp.status_code < 500:
            # MT-185: redact() in case GoTrue echoes an Authorization
            # header / Resend key on a misconfig response.
            logger.warning(
                "auth.login.gotrue_call status=%s email_h=%s "
                "trace_id=%s attempt=%d body=%s",
                resp.status_code,
                email_h,
                trace_id,
                attempt,
                redact(resp.text[:300]),
            )
            if resp.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
                # MT-906: surface the cooldown through ``AuthRateLimitedError``
                # so the unified handler in ``api.main`` flattens body +
                # ``Retry-After`` exactly like the local rate-limiter.
                # Pre-fix the route raised a bare ``HTTPException(429)`` —
                # the JSON body had no ``retry_after_s`` field, the
                # frontend's ``error_rate_limited_minutes`` countdown copy
                # never rendered, and the user couldn't tell whether the
                # cooldown was 1 minute or 1 hour.
                retry_after_s = _parse_gotrue_retry_after(
                    resp.headers.get("retry-after"),
                )
                raise AuthRateLimitedError(
                    "Magic-link cooldown active; try later.",
                    retry_after_s=retry_after_s,
                    bucket="gotrue",
                )
            if resp.status_code == status.HTTP_400_BAD_REQUEST:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "Magic-link send rejected.",
                )
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                _AUTH_COPY_GOTRUE_DOWN,
            )
        # 5xx — log and let the retry loop have another go.
        logger.warning(
            "auth.login.gotrue_call status=%s email_h=%s "
            "trace_id=%s attempt=%d body=%s",
            resp.status_code,
            email_h,
            trace_id,
            attempt,
            redact(resp.text[:300]),
        )
    # Retry budget exhausted on transient.
    logger.error(
        "auth.login.gotrue_call status=exhausted email_h=%s "
        "trace_id=%s last_status=%s last_err=%s",
        email_h,
        trace_id,
        last_status,
        last_err,
    )
    raise HTTPException(
        status.HTTP_502_BAD_GATEWAY,
        _AUTH_COPY_GOTRUE_DOWN,
    )


async def _ensure_ultra_admin_row(
    session: AsyncSession,
    email: str,
) -> None:
    """UPSERT the user row + flip ``is_admin`` / ``is_ultra_admin``.

    Idempotent — repeated logins are a no-op for a row that already has
    both columns set. Commits inline so a downstream GoTrue failure
    leaves the row in a consistent state.
    """
    await session.execute(
        text(
            "INSERT INTO users (email, is_admin, is_ultra_admin, plan) "
            "VALUES (:email, TRUE, TRUE, 'free') "
            "ON CONFLICT (email) DO UPDATE SET "
            "    is_admin = TRUE, "
            "    is_ultra_admin = TRUE",
        ).bindparams(email=email),
    )
    await session.commit()


@router.post("/login", status_code=status.HTTP_202_ACCEPTED)
async def login(
    payload: LoginIn,
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_db)],
    accept_language: Annotated[str | None, Header(alias="accept-language")] = None,
    _rl: Annotated[None, Depends(per_email_limiter)] = None,
    _ip_rl: Annotated[None, Depends(per_ip_login_limiter)] = None,
) -> dict[str, str]:
    """MT-19 three-branch login. See module docstring for the table.

    Returns 202 unconditionally on a successful path so the visitor can
    never tell which branch fired (response shape is identical across
    all three). Errors from the upstream surface as ``502 Bad Gateway``.

    MT-18: the visitor's locale is derived from the ``hireex-locale``
    cookie (set by next-intl on the frontend) or ``Accept-Language``,
    and forwarded to GoTrue both via the ``X-Locale`` header (custom
    template hook) and the localised subject in the ``data`` payload.
    """
    locale = locale_from_request(
        accept_language,
        request.cookies.get("hireex-locale"),
    )
    email = str(payload.email).strip().lower()
    # MT-68: validate ``next`` once at the entry point so every branch
    # below (ultra-admin / live / preflight) gets the same sanitised
    # value and the rejection log line lives in one place.
    next_path = _safe_next(payload.next)

    # P1-auth: a single try/except wrapper turns any unreachable-DB
    # raise (psycopg ``OperationalError``, ``DBAPIError``, broken pool)
    # into a friendly 503 ``{"detail": "Service warming up — try again."}``.
    # Without the wrap a Postgres restart during a cold-warm window
    # bubbles up as an unhandled 500 with the bare exception text — the
    # UI then falls back to the generic ``error_unknown`` copy and the
    # operator gets a Sentry alert with no user signal. ``SQLAlchemyError``
    # is the documented base for every async / sync driver exception.
    try:
        # ---- Branch 1: ultra-admin allowlist (env-pinned) -----------
        if is_ultra_admin_email(email, settings.admin.ultra_admins):
            await _ensure_ultra_admin_row(session, email)
            await _send_gotrue_otp(
                settings,
                email,
                locale,
                subject_key="magic_link_subject",
                body_key="magic_link_body_intro",
                next_path=next_path,
                request=request,
            )
            return {"status": "sent", "locale": locale}

        # ---- Branch 2: live mode OR already-approved email ----------
        mode = await get_mode(session, settings)
        approved = mode == "live" or await is_email_approved(session, email)
        if not approved and payload.invite_token:
            from core.admin.operator_service import (
                OperatorInviteError,
                accept_operator_invite,
            )

            try:
                await accept_operator_invite(
                    session,
                    token=payload.invite_token,
                    expected_email=email,
                )
                await session.commit()
                approved = True
            except (KeyError, OperatorInviteError):
                await session.commit()
        if approved:
            await _send_gotrue_otp(
                settings,
                email,
                locale,
                subject_key="magic_link_subject",
                body_key="magic_link_body_intro",
                next_path=next_path,
                request=request,
            )
            return {"status": "sent", "locale": locale}

        # ---- Branch 3: preflight + unknown — pending row + polite email
        referer = request.headers.get("referer")
        user_agent = request.headers.get("user-agent")
        ip = request.client.host if request.client else None
        # MT-635: snapshot the visitor's locale on the row so a future
        # polite-decline email can render in the same language they
        # signed up with. ``locale`` is already resolved up top from
        # the cookie + Accept-Language chain.
        await upsert_pending(
            session,
            email=email,
            referer=referer,
            ip=ip,
            user_agent=user_agent,
            preferred_locale=locale,
        )
        # MT-162: enqueue onto ``email_outbox`` BEFORE the commit so the
        # outbox row + the pending_invitations row land atomically. The
        # worker drains with exponential back-off — transients no longer
        # ghost the recipient on the "check your inbox" UI.
        # MT-636: render the preflight ack in the magic-link visual
        # shell. ``HireEx`` is the italic terracotta accent.
        pending_subject = i18n_t(locale, "invite_pending_subject")
        pending_body = i18n_t(locale, "invite_pending_body")
        await send_email(
            settings,
            to=email,
            subject=pending_subject,
            body=pending_body,
            html=render_branded_email(
                eyebrow=i18n_t(locale, "invite_pending_eyebrow"),
                headline=pending_subject,
                body=pending_body,
                accent_word="HireEx",
            ),
            session=session,
        )
        await session.commit()
    except SQLAlchemyError as exc:
        # Rollback so the connection returns to the pool clean. The
        # ``commit`` never reached, but ``upsert_pending`` may have
        # flushed; without the rollback the pool retains a poisoned
        # connection that 500s the next request that grabs it. Logged
        # at WARN (not ERROR) so the friendly 503 doesn't pollute the
        # alert budget — Sentry captures the underlying driver
        # exception via the DB layer's instrumentation.
        with contextlib.suppress(Exception):
            await session.rollback()
        logger.warning("auth.login db_unavailable err=%s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            _AUTH_COPY_DB_DOWN,
        ) from exc
    # Same neutral envelope as the live flow. The visitor sees a
    # "check your inbox" UI either way — the gate stays opaque.
    return {"status": "sent", "locale": locale}


# MT-385 — anti-scanner Continue gate.
#
# DEFENSES (each layer has one failure mode; layers stack independently):
#   L1. State held in a JS closure, NOT in a DOM attribute. The visible
#       form ships with ``state="" intk="" vja=""`` and gets hydrated
#       on pointer-down + submit. A sandbox that scrapes the rendered
#       HTML without executing our inline JS sees an empty ``state``
#       field on the visible form and posts a payload that fails the
#       MT-66 double-submit (``state == ""`` ≠ cookie state) → 403.
#   L2. Pointer-event interaction marker (``intk``). A live mouse
#       click / touch / Enter press fires ``pointerdown`` BEFORE the
#       form's submit handler runs; we copy the state into ``intk``
#       inside that listener. Headless sandboxes that drive submission
#       via ``HTMLFormElement.submit()`` skip the pointer events
#       entirely → ``intk`` empty → 403 ``via_scanner=no_pointer``.
#   L3. Click-dwell timing gate (``issued_ms`` packed into the cookie).
#       GET stamps ``"<state>.<issued_ms>"`` into the HttpOnly
#       ``__hx_state`` cookie; POST rejects when the wallclock dwell
#       is below 600 ms on the JS path or 1500 ms on the UA-flagged
#       scanner path. Real humans cannot perceive + click in under
#       ~400 ms (Fitts + reaction floor); enterprise sandboxes click
#       within 100-300 ms. Failure → 403 ``via_scanner=timing``.
#   L4. Double-submit cookie (legacy MT-66, retained). Cookie holds
#       ``state``, form holds ``state``, server constant-time compares.
#       A cross-origin POST with no cookie 403s before any other check.
#   L5. UA-fingerprint widening. When the User-Agent on POST matches a
#       known scanner string (SafeLinks, Proofpoint, Mimecast,
#       HeadlessChrome, …) the timing gate engages even on the no-JS
#       fallback. A no-JS human keeps the legacy MT-66 path intact.
#   L6. ``Cache-Control: no-store`` + ``Referrer-Policy: no-referrer``
#       + ``noindex,nofollow`` on the rendered page so a captured copy
#       on a proxy / archiver / browser back-cache cannot be replayed
#       and the form action URL never leaks via Referer.
#
# NO-JS FALLBACK CONTRACT:
#   * The ``<noscript>`` block contains the same form WITH the state
#     pre-filled server-side, so a real visitor who runs without JS
#     (a11y, Lynx, w3m, NoScript) can still tap Continue and finish.
#     Their POST has no ``vja`` / ``intk`` field; the timing + pointer
#     gates stay disengaged unless the UA matches a scanner pattern
#     (L5). A no-JS scanner with a known UA still loses on L3 timing.
#   * No third-party CAPTCHA, no Google reCAPTCHA, no remote tracker.
#     Vanilla JS only; one inline ``<script>`` tag (~30 LoC).
_CALLBACK_HTML = """\
<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="robots" content="noindex,nofollow">
<meta name="referrer" content="no-referrer">
<title>Confirming sign-in&hellip;</title>
<style>html,body{height:100%;margin:0;font-family:-apple-system,system-ui,sans-serif;background:#1a1715;color:#f5e9d8}body{display:flex;align-items:center;justify-content:center}main{text-align:center;padding:2rem;max-width:24rem}h1{font-size:1.4rem;margin:0 0 .5rem;font-weight:500}p{color:#bca992;font-size:.95rem;margin:0 0 1.5rem}button{display:inline-flex;align-items:center;justify-content:center;width:100%;height:2.75rem;padding:0 1.25rem;font-size:1rem;font-weight:500;color:#1a1715;background:#f5e9d8;border:none;border-radius:.5rem;cursor:pointer}button:hover{background:#fff}</style>
</head><body><main>
<h1>Almost there&hellip;</h1>
<p>One tap to finish signing in.</p>
<form id="f" method="POST" action="__ACTION__">
<input type="hidden" name="state" value="">
<input type="hidden" name="intk" value="">
<input type="hidden" name="vja" value="">
<button id="b" type="submit">Continue</button>
</form>
<noscript>
<form method="POST" action="__ACTION__">
<input type="hidden" name="state" value="__STATE__">
<button type="submit">Continue (no JavaScript)</button>
</form>
<p>JavaScript is disabled &mdash; tap Continue to finish signing in.</p>
</noscript>
<script>
(function(){
  // L1: state lives in this closure, not in a DOM attribute. A
  // sandbox that scrapes the rendered HTML without running our JS
  // sees ``state=""`` on the visible form and posts a payload that
  // fails the MT-66 double-submit check downstream.
  var STATE = "__STATE_JS__";
  var f = document.getElementById("f");
  var b = document.getElementById("b");
  if (!f || !b) return;
  // L2: pointer/keyboard interaction marker. Real input devices fire
  // ``pointerdown`` / ``mousedown`` / ``touchstart`` / ``keydown`` /
  // ``click`` events BEFORE (or as) the form submits; scripted
  // ``form.submit()`` and synthetic ``.click()`` in many sandboxes
  // skip them. MT-385 follow-up (2026-04-27 P0): added ``click`` —
  // iOS Safari + Voice Control + screen readers occasionally elide
  // pointerdown but always emit click on activation. ``keydown`` is
  // now any key (was ``Enter``/``Space`` only) because some assistive
  // tech synthesises Tab+Enter as one combined event.
  function stamp(){
    f.elements["state"].value = STATE;
    f.elements["intk"].value = STATE;
  }
  b.addEventListener("pointerdown", stamp, {once: true});
  b.addEventListener("mousedown", stamp, {once: true});
  b.addEventListener("touchstart", stamp, {once: true, passive: true});
  b.addEventListener("keydown", stamp, {once: true});
  b.addEventListener("click", stamp, {once: true});
  // Mark this submission as JS-driven so the server engages the
  // timing + pointer gates. Set on submit (not on load) so a sandbox
  // that just GETs and discards never sees the flag.
  f.addEventListener("submit", function(){
    // Belt-and-braces: re-stamp at submit time so a focus+Enter path
    // that bypassed every interaction listener still arrives
    // populated. Also covers Voice Control and accessibility tools
    // that activate the form without dispatching a separate click.
    if (!f.elements["state"].value) f.elements["state"].value = STATE;
    if (!f.elements["intk"].value) f.elements["intk"].value = STATE;
    f.elements["vja"].value = "1";
  });
})();
</script>
</main></body></html>"""


@router.get("/callback")
async def callback_get(
    token: str,
    request: Request,
    type: str = "magiclink",  # noqa: A002 — fixed by GoTrue's redirect schema
    redirect_to: str | None = None,
) -> Response:
    """Render a safe HTML page that POSTs to ``/auth/callback``.

    Email clients (Gmail, Outlook, security gateways) prefetch links to
    generate previews; that prefetch is a GET and would consume our
    one-shot magic-link token before the human ever clicks. By moving
    the actual ``/verify`` call to POST and serving an idempotent HTML
    page on GET, the prefetch becomes harmless.

    MT-270: the page does NOT auto-submit. Microsoft 365 SafeLinks,
    Proofpoint URL Defense, Mimecast URL Protect, Bitdefender GZ and
    Cisco Talos all GET the link AND render the response inside a
    JS-enabled scanner sandbox; an inline ``script.submit()`` would
    fire the POST inside that sandbox and burn the one-shot token
    before the human tap. The visible Continue button is now the only
    forward path — one extra tap for the user is the price of working
    behind any corporate email gateway.

    MT-66: the GET sets a short-lived ``__hx_state`` cookie carrying a
    random 16-byte token AND embeds the same token as a hidden form
    field. The POST handler enforces double-submit equality before
    contacting GoTrue; without the cookie+form pair (cross-origin POST,
    direct ``curl``) the verification 403s. Token + type + redirect_to
    are HTML-escaped before substitution so a payload containing
    ``"<>`` cannot reflect XSS into the form action.

    MT-385: the cookie value is now ``"<state>.<issued_ms>"`` so the
    POST handler can compute click-dwell against the GET's wallclock
    timestamp. The visible form ships with ``state=""`` (a JS closure
    delivers it on pointer-down), while the ``<noscript>`` fallback
    form carries the state inline so a no-JS visitor still completes
    the round-trip. See the ``# DEFENSES:`` block above
    :data:`_CALLBACK_HTML` for the full layered design.
    """
    if type not in {"magiclink", "signup"}:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            _AUTH_COPY_CALLBACK_TYPE,
        )
    # MT-66: validate redirect_to upstream so a bad ``next`` from the
    # email link never makes it into the rendered page.
    safe_redirect = _safe_next(redirect_to)
    state = secrets.token_urlsafe(16)
    # MT-385: stamp a wallclock-millisecond timestamp into the cookie
    # so the POST handler can compute click-dwell. The browser never
    # sees ``issued_ms`` directly (HttpOnly cookie), so a JS-aware
    # scanner cannot read it back to forge an older value.
    issued_ms = int(time.time() * 1000)
    # Build the action URL with URL-encoded query params so a token
    # containing ``&`` / ``"`` / ``<`` cannot break out of the attribute.
    parts = [f"token={_url_quote(token, safe='')}", f"type={_url_quote(type, safe='')}"]
    if safe_redirect:
        parts.append(f"redirect_to={_url_quote(safe_redirect, safe='/')}")
    action_qs = "&".join(parts)
    # Belt-and-braces: HTML-escape both placeholders before splicing into
    # the static template. The URL-encoded action is already attribute-
    # safe, but escape() costs nothing and protects against future
    # template edits that drop the encoding contract.
    action_attr = html.escape(f"/auth/callback?{action_qs}", quote=True)
    state_attr = html.escape(state, quote=True)
    # MT-385: ``__STATE_JS__`` is interpolated inside a JS double-quoted
    # string literal. ``token_urlsafe`` already restricts the alphabet
    # to ``[A-Za-z0-9_-]``, so no escaping is strictly required, but
    # we route through a deterministic backslash-escape pass to defend
    # against a future tightening of the token alphabet.
    state_js = state.replace("\\", "\\\\").replace('"', '\\"')
    body = (
        _CALLBACK_HTML.replace("__ACTION__", action_attr)
        .replace("__STATE__", state_attr)
        .replace("__STATE_JS__", state_js)
    )
    response = Response(
        content=body,
        media_type="text/html; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "X-Robots-Tag": "noindex, nofollow",
            # MT-385 (L6): defence-in-depth Referrer-Policy at the
            # response level mirrors the inline ``<meta>`` tag so a
            # browser that ignores the meta still strips the Referer
            # off the form POST.
            "Referrer-Policy": "no-referrer",
        },
    )
    # The state cookie mirrors the session cookie's secure resolution
    # rules so a dev http://localhost run can still set the cookie.
    cfg = get_settings().auth
    # MT-385: pack ``"<state>.<issued_ms>"`` so the POST handler can
    # compute click-dwell. Both halves are HttpOnly + server-issued so
    # no HMAC is required — a tampered cookie either fails the double-
    # submit (state half) or no-ops the timing gate (issued_ms half)
    # without compromising the existing MT-66 contract.
    response.set_cookie(
        key=_CALLBACK_STATE_COOKIE,
        value=f"{state}.{issued_ms}",
        max_age=_CALLBACK_STATE_MAX_AGE_S,
        httponly=True,
        secure=_resolve_cookie_secure(request, cfg),
        samesite="lax",
        path="/auth/callback",
    )
    return response


def _burn_state_cookie_on_exception(exc: HTTPException) -> HTTPException:
    """Stamp ``Set-Cookie: __hx_state=; Max-Age=0`` onto a 4xx response.

    MT-508: every failure path (state mismatch, GoTrue 401, dwell-gate
    reject, etc.) must burn the one-shot state cookie so a captured
    cookie + form ``state`` pair cannot be replayed within the
    cookie's 600s TTL. Mutates ``exc.headers`` in place.
    """
    burn_value = (
        f"{_CALLBACK_STATE_COOKIE}=; Path=/auth/callback; Max-Age=0; "
        f"HttpOnly; SameSite=Lax"
    )
    headers = dict(exc.headers or {})
    # If a Set-Cookie is already present, append; otherwise add.
    existing = headers.get("set-cookie")
    if existing:
        headers["set-cookie"] = f"{existing}, {burn_value}"
    else:
        headers["set-cookie"] = burn_value
    exc.headers = headers
    return exc


@router.post("/callback")
async def callback_post(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    token: str,
    type: str = "magiclink",  # noqa: A002 — fixed by GoTrue's redirect schema
    redirect_to: str | None = None,
    state: Annotated[str | None, Form()] = None,
    intk: Annotated[str | None, Form()] = None,
    vja: Annotated[str | None, Form()] = None,
    state_cookie: Annotated[
        str | None,
        Cookie(alias=_CALLBACK_STATE_COOKIE),
    ] = None,
    user_agent: Annotated[str | None, Header(alias="user-agent")] = None,
) -> RedirectResponse:
    """Verify a magic-link token, set the cookie, and redirect to onboarding.

    GoTrue v2.151.0 stamps the email link with ``type=signup`` the first
    time an address goes through ``/otp`` (no ``auth.users`` row exists
    yet) and ``type=magiclink`` on subsequent logins. ``recovery`` /
    ``invite`` / ``email_change`` ride the same callback URL but are
    out of scope for the magic-link-only flow today.

    The query-string ``token`` is the *token hash* (GoTrue's
    ``GET /verify`` handler aliases ``params.Token = params.TokenHash``;
    the email-link path emits the hashed form). Verification therefore
    POSTs ``{type, token_hash}`` to GoTrue's ``/verify``: the
    ``{type, token}`` shape requires an accompanying ``email`` field
    (``isEmailOtpVerification`` validation in GoTrue), which we do not
    have at callback time. Sending ``token_hash`` lets GoTrue resolve
    the user from the stored hash.

    MT-385: the POST honours the layered Continue-gate defences. See
    the ``# DEFENSES:`` block above :data:`_CALLBACK_HTML` for the
    full failure-mode matrix. Any rejection that fits a scanner-shape
    pattern (empty form state, missing pointer marker, sub-threshold
    click-dwell, or a known-scanner UA on the no-JS path) emits a
    structured ``auth.callback.via_scanner reason=… ua=…`` line so an
    operator can confirm the gate fired in production.
    """
    # MT-508: every failure path below MUST burn the one-shot state
    # cookie so a captured ``(__hx_state, form-state)`` pair cannot be
    # replayed within the cookie's 600s TTL. We wrap the body in a
    # try/except so any HTTPException raised here picks up a
    # ``Set-Cookie: __hx_state=; Max-Age=0`` directive on the way out.
    # The success path already calls ``response.delete_cookie(...)``
    # after the redirect is built.
    try:
        return await _callback_post_inner(
            request=request,
            settings=settings,
            token=token,
            type_=type,
            redirect_to=redirect_to,
            state=state,
            intk=intk,
            vja=vja,
            state_cookie=state_cookie,
            user_agent=user_agent,
        )
    except HTTPException as exc:
        raise _burn_state_cookie_on_exception(exc) from exc


async def _callback_post_inner(
    *,
    request: Request,
    settings: Settings,
    token: str,
    type_: str,
    redirect_to: str | None,
    state: str | None,
    intk: str | None,
    vja: str | None,
    state_cookie: str | None,
    user_agent: str | None,
) -> RedirectResponse:
    """Implementation half of :func:`callback_post` (MT-508 wrap helper)."""
    type = type_  # keep the existing variable name to avoid a wide rename
    if type not in {"magiclink", "signup"}:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            _AUTH_COPY_CALLBACK_TYPE,
        )
    # MT-385: split the cookie into ``(state_c, issued_ms)`` so the
    # legacy MT-66 double-submit and the new timing gate share one
    # source of truth. A malformed cookie returns ``(None, None)`` and
    # the double-submit check below fails closed.
    state_c, issued_ms = _split_state_cookie(state_cookie)
    is_js_path = vja == "1"
    is_scanner_ua = _looks_like_scanner_ua(user_agent)
    ua_redacted = redact((user_agent or "")[:200])

    # MT-385 follow-up (2026-04-27 P0): structured layer-pass / -fail
    # trace so an operator can see WHICH defence is winning in prod
    # without grepping the entire request log. Each ``layer_passed``
    # line means a real human cleared that gate; each ``layer_failed``
    # line is a 403 emit with the full diagnostic context (dwell, intk
    # presence, UA truncated). Pair the two streams to compute the
    # per-layer false-positive rate post-deploy.
    def _layer_passed(name: str, **kv: Any) -> None:
        extras = " ".join(f"{k}={v}" for k, v in kv.items())
        logger.info(
            "auth.callback.layer_passed name=%s js=%s ua_match=%s %s",
            name,
            is_js_path,
            is_scanner_ua,
            extras,
        )

    def _layer_failed(name: str, **kv: Any) -> None:
        extras = " ".join(f"{k}={v}" for k, v in kv.items())
        logger.warning(
            "auth.callback.layer_failed name=%s js=%s ua_match=%s ua=%s %s",
            name,
            is_js_path,
            is_scanner_ua,
            ua_redacted,
            extras,
        )

    # MT-66 + MT-385 L1+L4: double-submit token check. Both halves must
    # be present AND match (constant-time). A POST direct from curl, a
    # captured crafted form, or any third-party origin lacks the cookie
    # and 403s before GoTrue ever sees the token. The form ``state``
    # field is empty unless our inline JS (L1, closure-state pattern)
    # populated it on a real interaction OR the no-JS fallback form
    # carries it inline; either way an empty form ``state`` with a
    # present cookie is the signature of a sandbox that scraped HTML
    # without running our JS.
    if (
        not state
        or not state_c
        or not secrets.compare_digest(
            state,
            state_c,
        )
    ):
        # MT-385: log under a distinct reason so operators can grep
        # prod for a scanner spike without trawling the legacy CSRF
        # rejections.
        scanner_reason: str | None = None
        if state_c and not state and is_scanner_ua:
            scanner_reason = "fragment_missing_ua_match"
        elif state_c and not state:
            scanner_reason = "fragment_missing"
        if scanner_reason:
            logger.warning(
                "auth.callback.via_scanner reason=%s ua=%s",
                scanner_reason,
                ua_redacted,
            )
            _layer_failed(
                "L1",
                reason=scanner_reason,
                has_form=bool(state),
                has_cookie=bool(state_c),
            )
        else:
            logger.warning(
                "auth.callback invalid_state has_form=%s has_cookie=%s",
                bool(state),
                bool(state_c),
            )
            _layer_failed(
                "L4",
                reason="state_mismatch",
                has_form=bool(state),
                has_cookie=bool(state_c),
            )
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            _AUTH_COPY_STATE_BAD,
        )
    _layer_passed("L1", source="closure" if is_js_path else "noscript")
    _layer_passed("L4", source="double_submit")
    # MT-385 — L2: pointer-event / interaction marker. A JS-driven POST
    # MUST carry an ``intk`` matching the cookie state; a sandbox that
    # drives ``form.submit()`` without ever firing pointerdown /
    # mousedown / touchstart / keydown / click leaves ``intk`` empty
    # even though it set ``vja=1`` via the submit-listener. The submit
    # listener also stamps ``intk`` as belt-and-braces, so any user-
    # driven submit (button click, keyboard activation, screen-reader
    # synthesised activation) lands the marker — only scripted
    # ``HTMLFormElement.submit()`` (which skips the submit event)
    # leaves it empty.
    if is_js_path and (not intk or not secrets.compare_digest(intk, state_c)):
        logger.warning(
            "auth.callback.via_scanner reason=no_pointer has_intk=%s ua=%s",
            bool(intk),
            ua_redacted,
        )
        _layer_failed(
            "L2",
            reason="no_pointer",
            has_intk=bool(intk),
            intk_match=bool(
                intk and state_c and secrets.compare_digest(intk, state_c),
            ),
        )
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            _AUTH_COPY_STATE_BAD,
        )
    if is_js_path:
        _layer_passed("L2", source="interaction_event")
    # MT-385 — L3+L5: click-dwell timing gate. Engages on every JS-path
    # POST (200 ms floor — was 600 ms; loosened in MT-385 follow-up
    # after a wave of false-positives stranded real fast-tap users),
    # and on the no-JS path only when the UA fingerprint matches a
    # known enterprise URL scanner (1500 ms floor). A no-JS human
    # (a11y, Lynx, w3m) with a vanilla browser UA bypasses the gate
    # entirely so the MT-66 double-submit check carries the load. The
    # UA-fingerprint widening is intentionally scoped to the no-JS
    # path: a real user on the JS path is already gated by L1+L2+L3
    # so checking UA there would just turn a UA collision into a
    # double-block.
    if issued_ms is not None and (is_js_path or is_scanner_ua):
        now_ms = int(time.time() * 1000)
        dwell_ms = max(0, now_ms - issued_ms)
        threshold = _MIN_DWELL_MS_JS if is_js_path else _MIN_DWELL_MS_NOJS
        if dwell_ms < threshold:
            logger.warning(
                "auth.callback.via_scanner reason=timing "
                "dwell_ms=%s threshold_ms=%s js=%s ua_match=%s ua=%s",
                dwell_ms,
                threshold,
                is_js_path,
                is_scanner_ua,
                ua_redacted,
            )
            _layer_failed(
                "L3" if is_js_path else "L5",
                reason="timing",
                dwell_ms=dwell_ms,
                threshold_ms=threshold,
            )
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                _AUTH_COPY_STATE_BAD,
            )
        _layer_passed(
            "L3" if is_js_path else "L5",
            dwell_ms=dwell_ms,
            threshold_ms=threshold,
        )
    cfg = settings.auth
    headers: dict[str, str] = {}
    if cfg.gotrue_anon_key:
        headers["apikey"] = cfg.gotrue_anon_key

    # MT-700 root cause: GoTrue v2.188 ``POST /otp`` for an EXISTING
    # user (the typical "send me a magic-link" flow) stores the token
    # as ``recovery_token`` in ``auth.one_time_tokens`` — not as
    # ``magiclink_token``. ``POST /verify {type:"magiclink", token_hash}``
    # then 403s with ``otp_expired`` ("One-time token not found")
    # because the lookup is type-keyed. We don't know upfront whether
    # the operator's address is a fresh signup (``magiclink_token`` /
    # ``confirmation_token``) or a returning user (``recovery_token``),
    # so we try the recipe-pinned type first and fall through to
    # ``recovery`` on the not-found shape. Exactly one of the two will
    # match a real token; the other returns 403 without consuming.
    candidate_types = [type]
    if type == "magiclink":
        candidate_types.append("recovery")
    elif type == "signup":
        candidate_types.append("magiclink")
    resp = None
    last_body = ""
    async with httpx.AsyncClient(timeout=10.0) as client:
        for try_type in candidate_types:
            try:
                resp = await client.post(
                    f"{cfg.gotrue_url}/verify",
                    json={"type": try_type, "token_hash": token},
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "auth.callback gotrue_transport_error type=%s err=%s",
                    try_type,
                    exc,
                )
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED,
                    _AUTH_COPY_LINK_BAD,
                ) from exc
            if resp.status_code < 400:
                if try_type != type:
                    logger.info(
                        "auth.callback.gotrue_verify_fallback "
                        "primary=%s used=%s status=%s",
                        type,
                        try_type,
                        resp.status_code,
                    )
                break
            last_body = redact(resp.text[:300])
            # Only fall through on the "not found" / "expired" shape;
            # any other 4xx is terminal.
            if not (
                resp.status_code in (401, 403, 404)
                and ("otp_expired" in last_body or "not found" in last_body.lower())
            ):
                break
    if resp is None or resp.status_code >= 400:
        logger.warning(
            "auth.callback gotrue_verify_failed type=%s status=%s body=%s",
            type,
            resp.status_code if resp else "transport",
            last_body,
        )
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            _AUTH_COPY_LINK_BAD,
        )
    body = resp.json()
    access_token = body.get("access_token")
    if not access_token:
        # GoTrue 2xx without an access_token would be a contract break;
        # treat as auth failure rather than crashing on KeyError.
        logger.error(
            "auth.callback gotrue_missing_access_token body_keys=%s",
            list(body.keys()),
        )
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            _AUTH_COPY_LINK_BAD,
        )
    # MT-68: honour the deep-link the magic-link form / email-link
    # carried through. ``_safe_next`` rejects anything that isn't a
    # same-origin path so a hostile ``redirect_to=//evil`` falls back
    # to the onboarding entry point instead of pivoting the verified
    # session off-host. The onboarding gate itself decides "first-time
    # vs returning" so that fallback does not trap returning users.
    target_path = _safe_next(redirect_to) or "/onboarding"
    # MT-661 (P0): emit a RELATIVE Location so the redirect target rides
    # whatever origin the proxy chain (Caddy → Next.js Edge route) is
    # actually serving on. The previous absolute build
    # (f"{public_origin}{target_path}") meant a misconfigured
    # ``HIREEX_WEB__PUBLIC_ORIGIN`` (e.g. unset → default
    # ``http://localhost:3000``, or a stale value left over from a dev
    # bring-up) leaked into the ``Location`` header and the user landed
    # on a host they could not reach. RFC 7231 §7.1.2 explicitly allows
    # a relative-reference URI in ``Location`` and every browser
    # resolves it against the request URL — so a relative
    # ``/onboarding`` is both safer (no env coupling) and shorter.
    response = RedirectResponse(
        url=target_path,
        status_code=status.HTTP_303_SEE_OTHER,
    )
    # MT-66: burn the one-shot state cookie immediately so a replay
    # cannot reuse it for a second token. SameSite=Lax mirrors the
    # set-cookie call in the GET handler so the browser actually drops
    # the right entry from its jar.
    response.delete_cookie(
        key=_CALLBACK_STATE_COOKIE,
        path="/auth/callback",
    )
    # MT-60: align cookie Max-Age with the JWT ``exp`` claim instead of
    # GoTrue's ``expires_in`` (refresh-token TTL). The browser cookie
    # *is* our access-token vehicle — the two lifetimes must agree, or
    # bumping ``GOTRUE_JWT_EXP`` silently logs every user out at 1 h
    # while their JWT remains valid for the full configured window.
    cookie_max_age = 3600
    # Sonar S5659 (P0): verify the GoTrue-minted JWT signature with the
    # shared HS256 secret before trusting the ``exp`` claim. The token was
    # just returned by GoTrue ``/verify``; a signature mismatch here means
    # ``GOTRUE_JWT_SECRET`` has drifted from ``settings.auth.jwt_secret``
    # and downstream surfaces (``get_current_user``) would 401 anyway, so
    # falling back to the 3600 s default cookie age is safe — the user
    # gets a session whose cookie outlives the token's actual ``exp`` only
    # in the misconfig case the next ``/auth/session`` probe will surface.
    with contextlib.suppress(JWTError):
        claims = jwt.decode(
            access_token,
            cfg.jwt_secret,
            algorithms=["HS256"],
            options={"verify_aud": False},
        )
        exp_ts = int(claims.get("exp") or 0)
        if exp_ts > 0:
            cookie_max_age = max(60, exp_ts - int(time.time()))
    # P1-cookie: every session-cookie write threads through
    # ``AuthSettings.cookie_attrs`` so the three valid deploy shapes
    # (prod host-only with ``__Host-`` prefix, prod domain-scoped, dev
    # http://localhost bare) ship a coherent attribute bag. The helper
    # refuses the nonsensical combinations (``__Host-`` with Domain,
    # ``__Host-`` without Secure, SameSite=None) so a misconfig fails
    # the request rather than silently shipping a cookie the browser
    # drops.
    secure_flag = _resolve_cookie_secure(request, cfg)
    response.set_cookie(
        value=access_token,
        max_age=cookie_max_age,
        **cfg.cookie_attrs(secure=secure_flag),
    )
    return response


@router.get("/session")
async def session(
    current_user: Annotated[User, Depends(get_current_user)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Read-only session probe — the contract behind ``/api/auth/me`` (MT-08).

    Returns the minimum a client needs to render gating decisions:

    * ``user_id`` — UUID string.
    * ``email`` — citext email; case-preserved at insertion.
    * ``plan_tier`` — ``free`` / ``plus`` / ``pro`` slug.
    * ``plan_renews_at`` — ISO-8601 or ``None`` (Free / never set).
    * ``caps_remaining`` — ``{base_metric: remaining_int}`` for each
      surfaced base metric, tier-resolved before lookup. Unbounded
      caps surface as the JS-friendly sentinel ``None`` (the client
      hook coerces to ``Infinity``).

    No ``Set-Cookie``: the cookie is owned by ``/auth/callback``;
    this endpoint never touches it.
    """
    plan = Plan(current_user.plan)
    # Lazy Redis connect — most session pings hit a connected client
    # already, but the very first request after API boot may not.
    if _redis_cache.client is None or not _redis_cache.connected:
        with contextlib.suppress(Exception):
            await _redis_cache.connect()
    client = _redis_cache.client if _redis_cache.connected else None
    tz_name = getattr(current_user, "timezone", None)
    caps_remaining: dict[str, int | None] = {}
    for base in _SESSION_CAP_METRICS:
        metric = resolve_cap_metric(base, plan)
        cap = FEATURES.get(metric, {}).get("daily_cap")
        if cap is None:
            caps_remaining[base] = None  # unlimited; client → Infinity
            continue
        used = (
            await get_today(client, current_user.id, metric, tz_name=tz_name)
            if client is not None
            else 0
        )
        caps_remaining[base] = max(0, cap - used)

    # MT-51: Nerd Pack entitlement. The flag is true iff the user has
    # the column set AND the subscription window is open (NULL =
    # active until cancelled). Admins do NOT need the column flipped —
    # the frontend ``useEntitlement('nerd_pack')`` short-circuits on
    # is_admin, so we keep the column off for admins to reflect that
    # they didn't pay (audit trail honesty).
    nerd_pack_until = getattr(current_user, "nerd_pack_until", None)
    has_nerd_pack_flag = bool(getattr(current_user, "has_nerd_pack", False))
    nerd_pack_active = has_nerd_pack_flag and (
        nerd_pack_until is None or nerd_pack_until > datetime.now(UTC)
    )

    return {
        "user_id": str(current_user.id),
        "email": current_user.email,
        "plan_tier": current_user.plan,
        "plan_renews_at": (
            current_user.plan_renews_at.isoformat()
            if current_user.plan_renews_at
            else None
        ),
        "caps_remaining": caps_remaining,
        # MT-19: drives the "Admin" link in the user menu. Both flags
        # ride together so the frontend can hide the destructive
        # buttons when the user is admin-but-not-ultra.
        "is_admin": bool(getattr(current_user, "is_admin", False)),
        "is_ultra_admin": bool(getattr(current_user, "is_ultra_admin", False)),
        # MT-51: paid-addon entitlements. Frontend `useEntitlement`
        # falls back to false when the field is absent, so the bag is
        # safe to extend with future addons without renaming.
        "entitlements": {
            "nerd_pack": nerd_pack_active,
            "nerd_pack_expires": (
                nerd_pack_until.isoformat() if nerd_pack_until else None
            ),
        },
        # MT-09: lets the /account page decide whether to show the
        # "Manage billing" portal button without leaking the LS
        # customer id itself to the browser.
        "has_billing_customer": bool(current_user.billing_customer_id),
        # MT-524: dunning grace breadcrumb. Non-NULL ⇒ the user's last
        # renewal charge declined and LS is in its retry window. The
        # frontend renders a banner on /account / (main)/layout.tsx
        # warning of the impending downgrade. NULL ⇒ healthy (no banner).
        "payment_grace_until": (
            current_user.payment_grace_until.isoformat()
            if getattr(current_user, "payment_grace_until", None)
            else None
        ),
        # MT-43: when an ultra-admin impersonates another user, the dep
        # attaches the real actor as ``_real_user``. Surface the target
        # email here so the frontend can show the impersonation banner.
        "impersonated_as": current_user.email
        if getattr(current_user, "_real_user", None) is not None
        else None,
    }


def _logout_origin_ok(request: Request, settings: Settings) -> bool:
    """Return ``True`` iff the ``Origin`` header matches the deploy.

    MT-509: defence-in-depth on top of ``SameSite=Lax``. A malicious
    page can include ``<form method="POST" action="https://api.hire
    ex.ai/auth/logout">`` and the SameSite=Lax session cookie would
    still ride along on the top-level POST in some browsers; the
    origin check refuses any cross-origin POST so a CSRF logout cannot
    silently churn retention. Allows ``Origin: null`` (sandbox / file
    URL) only when no origin is configured for the deploy (dev/test).
    """
    expected = (settings.web.public_origin or "").strip().rstrip("/")
    incoming = (request.headers.get("origin") or "").strip().rstrip("/")
    if not expected:
        # Misconfigured deploy: prefer the legacy "trust the cookie"
        # behaviour over breaking every dev box. Operators should pin
        # ``HIREEX_WEB__PUBLIC_ORIGIN`` in prod (already required by
        # the cookie attrs validator).
        return True
    if not incoming:
        # No Origin header — old browsers + same-site fetches without
        # a referrer policy. SameSite=Lax already blocks the
        # cross-origin top-level POST in modern browsers; treat as OK
        # so a same-origin AJAX without an explicit Origin header
        # still works.
        return True
    return incoming == expected


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
    hireex_session: Annotated[
        str | None,
        Cookie(alias="hireex-session"),
    ] = None,
    # MT-188: also accept the prefixed name on host-only deploys.
    host_hireex_session: Annotated[
        str | None,
        Cookie(alias="__Host-hireex-session"),
    ] = None,
) -> Response:
    """Revoke the presented JWT and clear the session cookie (MT-21).

    Reads the JWT from the ``hireex-session`` HttpOnly cookie (preferred)
    or ``Authorization: Bearer …`` header, decodes it WITHOUT verifying
    expiry — an expired or signature-stale token still gets a clean
    cookie-clear so a confused client cannot ghost a stale credential —
    and stamps ``user_sessions.revoked_at`` for the matching ``jti``.
    Subsequent calls to any protected route with the same JWT will hit
    the kill-switch in ``get_current_user`` and 401.

    Idempotent: missing token, unknown ``jti``, or already-revoked
    session all return 204 with the cookie cleared. The cookie-clear
    mirrors the ``/auth/callback`` set: same name + domain + path so
    the browser actually drops the cookie.

    Returns:
        ``204 No Content`` with cookie-clear ``Set-Cookie`` headers for
        BOTH the legacy ``hireex-session`` and the MT-188 prefixed
        ``__Host-hireex-session`` so a rolling rename never leaves a
        zombie cookie in the jar. SameSite/Secure attributes mirror the
        configured policy.
    """
    # MT-509: refuse any cross-origin POST. Pre-fix a malicious page
    # could embed ``<form method="POST" action="…/auth/logout">`` and
    # silently log out any visitor with a live session cookie. The
    # SameSite=Lax flag was the only barrier; making this an explicit
    # 403 hardens the gate beyond the browser default.
    if not _logout_origin_ok(request, settings):
        logger.info(
            "logout.origin_mismatch origin=%s",
            (request.headers.get("origin") or "")[:200],
        )
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Origin mismatch.",
        )
    cfg = settings.auth
    # MT-188: prefer the prefixed cookie when present (host-only deploy);
    # fall back to the legacy name so a rolling rename does not strand
    # already-issued sessions.
    token = extract_token(
        authorization,
        host_hireex_session or hireex_session,
    )
    if token:
        # Sonar S5659 (P0): verify the JWT signature before reading
        # ``jti``. The previous "unverified read" contract (MT-67) relied
        # on the row-lookup miss to absorb forged tokens — but an
        # attacker who can submit arbitrary JWTs to ``/auth/logout``
        # can flood ``revoke_session`` writes / audit logs with
        # cherry-picked ``jti`` values, which is the exact misuse
        # S5659 flags. We verify the signature with the GoTrue-shared
        # HS256 secret while keeping ``verify_exp=False`` so an
        # expired-but-properly-signed token still flips the kill-switch
        # (the original MT-67 intent). Stale-secret tokens after a
        # rotation are correctly rejected here — the cookie still gets
        # cleared below, and natural expiry handles the kill-switch
        # since post-rotation the token is no longer valid anywhere.
        try:
            claims = jwt.decode(
                token,
                cfg.jwt_secret,
                algorithms=["HS256"],
                options={"verify_exp": False, "verify_aud": False},
            )
        except JWTError as exc:
            # Surface a single audit line so an operator can spot
            # cookie-probe / junk-token traffic post-incident.
            logger.info("logout.bad_token err=%s", exc)
            claims = None
        if claims is not None:
            jwt_id = (claims.get("jti") or "").strip()
            if jwt_id:
                # ``revoke_session`` flushes; ``get_db`` ctxmgr commits
                # on exit. The previous explicit ``db.commit()`` here
                # would also flush any pending write the route had not
                # yet committed — a footgun for any future audit row
                # added before this point.
                revoked = await revoke_session(db, jwt_id)
                logger.info(
                    "logout.revoked jti=%s rows_changed=%s",
                    jwt_id,
                    revoked,
                )
            else:
                logger.info("logout.no_jti")
    else:
        logger.info("logout.no_token")
    # P1-cookie: clear every cookie shape this deploy could have issued.
    # ``cookie_attrs`` is the canonical bag for the *currently-resolved*
    # name; we then sweep the alternate names (legacy bare ↔ prefixed)
    # so a rolling Secure-flag flip or a half-rolled rename never leaves
    # a zombie session in the jar. ``__Host-`` is paired with the matching
    # attribute set explicitly because the prefix forbids Domain — we
    # cannot reuse ``cfg.cookie_attrs`` for the alternate shape when the
    # prod attrs carry a Domain.
    secure_flag = _resolve_cookie_secure(request, cfg)
    base_attrs = cfg.cookie_attrs(secure=secure_flag)
    cleared_names: set[str] = set()
    # 1) The shape we'd set RIGHT NOW.
    response.delete_cookie(**base_attrs)
    cleared_names.add(base_attrs["key"])
    # 2) Bare legacy name (under whichever Domain the deploy carries).
    #    Skip if it equals the name we just cleared.
    if cfg.cookie_name not in cleared_names:
        response.delete_cookie(
            key=cfg.cookie_name,
            domain=cfg.cookie_domain or None,
            path="/",
            secure=secure_flag,
            httponly=True,
            samesite=base_attrs["samesite"],
        )
        cleared_names.add(cfg.cookie_name)
    # 3) ``__Host-hireex-session`` shape — only valid host-only +
    #    Secure, so emit with no Domain regardless of cfg.cookie_domain
    #    so a redeploy that flipped from domain-scoped to host-only
    #    still sweeps the orphan cookie out of the jar.
    host_prefixed = cfg.resolve_cookie_name(secure=True)
    if (
        host_prefixed.startswith(cfg._HOST_PREFIX)
        and host_prefixed not in cleared_names
    ):
        response.delete_cookie(
            key=host_prefixed,
            domain=None,
            path="/",
            secure=True,
            httponly=True,
            samesite=base_attrs["samesite"],
        )
        cleared_names.add(host_prefixed)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/invite/{token}")
async def read_operator_invite(
    token: str,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Inspect an operator invitation token for the ``/welcome?invite=`` flow."""
    from core.admin.operator_service import inspect_operator_invite

    try:
        info = await inspect_operator_invite(session, token=token)
    except KeyError as exc:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Invitation not found.",
        ) from exc

    if info["status"] == "withdrawn":
        raise HTTPException(
            status.HTTP_410_GONE,
            "This invitation was withdrawn by the operator.",
        )
    if info["status"] == "expired":
        raise HTTPException(
            status.HTTP_410_GONE,
            "This invitation has expired.",
        )
    return {
        "status": info["status"],
        "email": info["email"],
        "expires_at": info["expires_at"],
    }


@router.post("/invite/accept")
async def accept_invite_endpoint(
    payload: AcceptInviteIn,
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_db)],
    accept_language: Annotated[str | None, Header(alias="accept-language")] = None,
) -> dict[str, Any]:
    """Redeem a valid operator invite token, granting access and sending sign-in link."""
    from core.admin.operator_service import (
        OperatorInviteError,
        accept_operator_invite,
    )

    locale = locale_from_request(
        accept_language,
        request.cookies.get("hireex-locale"),
    )
    next_path = _safe_next(payload.next)

    try:
        accepted = await accept_operator_invite(session, token=payload.token)
    except KeyError as exc:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Invitation not found.",
        ) from exc
    except OperatorInviteError as exc:
        await session.commit()
        raise HTTPException(
            status.HTTP_410_GONE,
            str(exc),
        ) from exc

    await session.commit()

    if payload.send_magic_link:
        await _send_gotrue_otp(
            settings,
            accepted["email"],
            locale,
            subject_key="magic_link_subject",
            body_key="magic_link_body_intro",
            next_path=next_path,
            request=request,
        )

    return {
        "status": "accepted",
        "email": accepted["email"],
        "sign_in_sent": payload.send_magic_link,
        "message": (
            f"Invitation accepted for {accepted['email']}. Check your inbox for your sign-in link."
            if payload.send_magic_link
            else f"Invitation accepted for {accepted['email']}. You can now sign in."
        ),
    }
