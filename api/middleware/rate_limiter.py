"""Sliding-window per-IP rate limiter as a Starlette middleware.

Backends (MT-215):

* ``redis`` (default): atomic ``ZADD`` + ``ZREMRANGEBYSCORE`` + ``ZCARD``
  pipeline against the lifespan-managed Redis singleton in
  :mod:`core.cache.redis_helper`. Multi-replica safe — every API replica
  shares the same window state, so the per-IP cap stays at the
  configured value regardless of replica count.
* ``memory``: process-local ``deque`` of request timestamps per client
  IP. Correct on single-replica deploys (today's default) and the
  pristine fallback when Redis is offline. With N>1 replicas the
  effective cap becomes ``per_minute × replica_count`` because each
  replica's dict is independent — that's the multi-replica trap MT-215
  closes by defaulting the operator to the Redis backend.

Resolution: ``HIREEX_RATE_LIMIT_BACKEND`` env (``redis|memory``,
default ``redis``). The default keeps single-replica deploys working
(Redis is already required for RQ + the auth limiters per MT-598) and
becomes a no-op preflight when a 2nd replica lands. When Redis is
unreachable the middleware degrades to in-memory + a structured
``rate_limit.degraded`` debug log so a brief Redis outage can never
503 the surface.

Caveats:

- Per-IP keying is correct as long as ``request.client.host`` reflects
  the real visitor's address. Behind a reverse proxy (Caddy / Cloudflare)
  uvicorn MUST be launched with ``--proxy-headers --forwarded-allow-ips=*``
  so the client IP is rewritten from ``X-Forwarded-For`` (MT-183). Without
  that flag the limiter collapses every public visitor onto the proxy's
  loopback IP and the cap saturates in aggregate.
- Streaming endpoints under ``/procs/`` are exempt by prefix, because the
  middleware's sliding-window accounting assumes short requests; SSE
  connections stay open for minutes and would immediately saturate the
  counter for the originating IP.
"""

from __future__ import annotations

from collections import OrderedDict, defaultdict, deque
from collections.abc import Awaitable, Callable
import ipaddress
import logging
import os
import time

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger(__name__)

_WINDOW_SECONDS = 60

# MT-02 / MT-65 — per-email magic-link send limiter. Hardcoded cap (5/h)
# keyed on the canonical mailbox identity; Redis owns the window state
# when connected (multi-replica safe), with a bounded in-memory LRU
# fallback so a Redis outage cannot strand the auth surface or leak RAM.
_EMAIL_WINDOW_SECONDS = 3600
_EMAIL_LIMIT = 5


class AuthRateLimitedError(HTTPException):
    """429 raised by the auth-side limiters with a ``retry_after_s`` hint.

    P1-auth: subclass instead of plain :class:`HTTPException` so a
    matching exception handler in ``api.main`` can flatten the body to
    ``{"detail": "...", "retry_after_s": N}``. The ``retry_after_s``
    attribute is the number of seconds the caller should wait before
    retrying — derived from the sliding-window head, with a one-second
    floor so a stale window still hands the client an actionable hint.

    Attributes:
        retry_after_s: Seconds until the next retry is permitted.
        bucket: Diagnostic tag (``"email"`` / ``"ip"``) — useful for
            log correlation, never serialised back to the client.
    """

    def __init__(
        self,
        detail: str,
        *,
        retry_after_s: int,
        bucket: str,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detail,
            headers={"Retry-After": str(max(1, int(retry_after_s)))},
        )
        self.retry_after_s = max(1, int(retry_after_s))
        self.bucket = bucket


# In-memory fallback: bounded LRU. Capped so an attacker firing random
# <unique>@<unique>.tld cannot grow the dict unboundedly.
_EMAIL_FALLBACK_MAX_KEYS = 10_000
_email_windows: OrderedDict[str, deque[float]] = OrderedDict()

# MT-183 — per-IP cap on /auth/login. The per-email limiter alone lets
# an enumerator distribute across addresses for free. 20 / hour matches
# the prod Caddy edge limit; gives normal users plenty of headroom but
# refuses a script firing one request per email from one IP.
_IP_LOGIN_WINDOW_SECONDS = 3600
_IP_LOGIN_LIMIT = 20
_IP_LOGIN_FALLBACK_MAX_KEYS = 10_000
_ip_login_windows: OrderedDict[str, deque[float]] = OrderedDict()


_GMAIL_DOMAINS: frozenset[str] = frozenset({"gmail.com", "googlemail.com"})


def _trusted_proxy_cidrs() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Parse :attr:`AuthSettings.trusted_proxy_cidrs` once per process.

    Re-resolves on every call (cheap; the typical list is < 5 CIDRs).
    Invalid CIDRs are dropped with a one-line warning so a typo on
    ``HIREEX_AUTH__TRUSTED_PROXY_CIDRS`` doesn't bring down the API.
    """
    from core.config import AuthSettings  # local import — cycle safe

    raw = AuthSettings().trusted_proxy_cidrs
    parsed: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for cidr in raw:
        try:
            parsed.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            logger.warning("auth.trust.bad_cidr cidr=%r", cidr)
    return parsed


def _is_trusted_peer(peer_ip: str) -> bool:
    """``True`` iff ``peer_ip`` is inside any configured trusted CIDR."""
    if not peer_ip:
        return False
    try:
        addr = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    return any(addr in net for net in _trusted_proxy_cidrs())


def _resolve_client_ip(request: Request) -> str:
    """Return the caller's IP, honouring XFF only when the peer is trusted.

    MT-502: pre-fix, both rate limiters and the audit-row writer trusted
    the left-most ``X-Forwarded-For`` hop blindly. An attacker hitting
    the API container directly (or via a misconfigured edge that does
    not strip XFF) could put any IP in the header and pivot every
    per-IP bucket. The fix gates the XFF read on
    :attr:`AuthSettings.trusted_proxy_cidrs` — when the connecting
    peer is NOT in the trust list the header is ignored and the raw
    ``request.client.host`` is used.
    """
    peer_ip = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for", "")
    forwarded_ip = forwarded.split(",")[0].strip() if forwarded else ""
    if forwarded_ip and _is_trusted_peer(peer_ip):
        return forwarded_ip
    return peer_ip or forwarded_ip or "unknown"


def _collapse_ip_for_quota(ip: str) -> str:
    """Collapse an IP to a stable per-prefix bucket key (MT-501).

    Every modern ISP hands out at least a /64 IPv6 prefix per customer
    (often a /56), so each /128 inside that pool is a different
    bucket if we key on the raw address — an attacker on IPv6 has
    2^64 free buckets to spread enumeration across. We collapse IPv6
    to /64 (matching the privacy-mask in
    :func:`core.observability.auth_events.mask_ip` which goes to /48).
    IPv4 is left at /32 (single host) because a coffee-shop NAT must
    still allow many users to log in concurrently.

    Returns the original string when the input is not a valid IP
    address (``"unknown"``, ``"testclient"``, malformed XFF), so the
    helper is safe to use unconditionally on the limiter hot path.
    """
    if not ip:
        return ip
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address):
        # ``ip_network(.../64, strict=False)`` returns the network with
        # the host bits zeroed; ``network_address`` is the canonical
        # bucket key. Compressed form keeps the Redis suffix short.
        net = ipaddress.ip_network(f"{addr.compressed}/64", strict=False)
        return f"{net.network_address.compressed}/64"
    # IPv4: single-host bucket (NAT considerations — see docstring).
    return ip


def _normalize_email_for_quota(email: str) -> str:
    """Collapse Gmail-style aliases onto a single quota bucket.

    Gmail treats ``first.last+tag@gmail.com``, ``f.i.r.s.t.last@gmail.com``,
    and ``firstlast@gmail.com`` as the same mailbox, so an attacker with one
    address can mint N spellings to multiply the per-email cap by N.
    Strip ``+suffix`` and remove dots from the local-part for known
    aliasing domains; leave non-Gmail addresses untouched (their
    plus-tag and dot semantics vary).
    """
    raw = (email or "").strip().lower()
    if "@" not in raw:
        return raw
    local, _, domain = raw.partition("@")
    if domain in _GMAIL_DOMAINS:
        local = local.split("+", 1)[0].replace(".", "")
        # All Gmail variants funnel into the canonical gmail.com domain
        # so googlemail.com aliases share the bucket too.
        domain = "gmail.com"
    else:
        # Non-Gmail mailboxes: still collapse the +suffix because it is
        # the most common abuse pattern across providers; preserve dots
        # because some providers treat them as significant.
        local = local.split("+", 1)[0]
    return f"{local}@{domain}"


def _resolve_backend() -> str:
    """Return the configured rate-limit backend (``redis``/``memory``).

    Reads ``HIREEX_RATE_LIMIT_BACKEND`` once per call. Unknown values
    fall back to ``redis`` with a one-line warning so a typo cannot
    silently downgrade the cap to per-replica accounting.
    """
    raw = (os.environ.get("HIREEX_RATE_LIMIT_BACKEND") or "redis").strip().lower()
    if raw not in {"redis", "memory"}:
        logger.warning(
            "rate_limit.bad_backend value=%r — falling back to redis",
            raw,
        )
        return "redis"
    return raw


async def _redis_global_limit_check(
    key: str,
    now: float,
) -> tuple[int, float | None]:
    """Atomic Redis-backed sliding window for the global IP limiter.

    Identical pipeline shape to :func:`_redis_limit_check` (auth
    limiters) — single round-trip ``ZREMRANGEBYSCORE`` + ``ZADD`` +
    ``ZCARD`` + ``EXPIRE`` + ``ZRANGE``. Returns ``(post_add_count,
    oldest_ts)`` or ``(-1, None)`` when Redis is unreachable so the
    caller can fall back to the in-memory window.
    """
    try:
        from core.cache.redis_helper import cache as _cache
    except Exception:
        return (-1, None)
    if _cache.client is None or not _cache.connected:
        try:
            await _cache.connect()
        except Exception:
            return (-1, None)
        if _cache.client is None or not _cache.connected:
            return (-1, None)
    try:
        pipe = _cache.client.pipeline()
        pipe.zremrangebyscore(key, 0, now - _WINDOW_SECONDS)
        pipe.zadd(key, {f"{now:.6f}": now})
        pipe.zcard(key)
        # Slack TTL so Redis reaps idle buckets and a sparse attacker
        # cannot leak keys forever.
        pipe.expire(key, _WINDOW_SECONDS + 60)
        pipe.zrange(key, 0, 0, withscores=True)
        _, _, count, _, oldest = await pipe.execute()
    except Exception as exc:
        logger.warning("rate_limit.global_redis_unavailable err=%s", exc)
        return (-1, None)
    oldest_ts: float | None = None
    if oldest:
        try:
            oldest_ts = float(oldest[0][1])
        except (TypeError, ValueError, IndexError):
            oldest_ts = None
    return (int(count), oldest_ts)


class RateLimiterMiddleware(BaseHTTPMiddleware):
    """Sliding-window rate limiter keyed by ``request.client.host``.

    MT-215: backend pluggable via ``HIREEX_RATE_LIMIT_BACKEND``. The
    Redis backend uses ``core.cache.redis_helper.cache`` (lifespan-
    managed singleton per MT-598) so every API replica shares the same
    window state. When Redis is unreachable the middleware degrades to
    a process-local ``deque`` so a 1-replica dev deploy stays alive
    without Redis. On N>1 replicas the operator MUST keep the default
    ``redis`` backend — the memory fallback splits the cap per replica.

    Args:
        app: Wrapped ASGI app.
        per_minute: Maximum requests allowed in any rolling 60-second
            window. Defaults to 60.
        exempt_prefixes: Path prefixes that bypass rate limiting entirely.
            SSE endpoints under ``/procs/`` are exempt by default because
            long-lived streams would otherwise saturate the window.
        exempt_ips: Settings-driven IP allowlist (MT-183). Defaults to
            empty so a misconfigured prod instance does not bypass the
            limit on any address; ``testclient`` is always present so
            Starlette's TestClient does not 429 itself in CI.
        backend: ``"redis"`` or ``"memory"``. ``None`` (default) reads
            :func:`_resolve_backend` so the env var wins; tests pin the
            kwarg directly to bypass env state.
    """

    def __init__(
        self,
        app: Callable[..., Awaitable[Response]],
        *,
        per_minute: int = 60,
        exempt_prefixes: tuple[str, ...] = ("/procs/",),
        exempt_ips: tuple[str, ...] = (),
        backend: str | None = None,
    ) -> None:
        super().__init__(app)
        self.per_minute = per_minute
        self.exempt = exempt_prefixes
        # MT-183: ``testclient`` always exempt so pytest's Starlette
        # TestClient does not 429 itself; production callers must pin
        # their own list (defaults to empty otherwise).
        self._exempt_ips: frozenset[str] = frozenset(exempt_ips) | {"testclient"}
        self._windows: dict[str, deque[float]] = defaultdict(deque)
        # Resolve at construction — env var is process-level, not
        # per-request. Tests pinning the backend via kwarg short-
        # circuit the env read.
        self._backend = (backend or _resolve_backend()).lower()

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Enforce the window and decorate the outgoing response headers."""
        path = request.url.path
        if any(path.startswith(p) for p in self.exempt):
            return await call_next(request)

        # MT-502: only honour XFF when the connecting peer is in
        # :attr:`AuthSettings.trusted_proxy_cidrs`. Pre-fix the
        # left-most XFF hop was trusted blindly so any direct caller
        # could pin every per-IP bucket on an attacker-supplied
        # address. Behind Caddy uvicorn rewrites ``client.host`` from
        # the trust chain before the request gets here; this is just
        # the defence-in-depth.
        ip = _resolve_client_ip(request) or "unknown"
        # MT-183: settings-driven exemption (defaults to []). The hard
        # loopback whitelist used to bypass the limit for every public
        # client behind Caddy because uvicorn lacked ``--proxy-headers``;
        # we now run uvicorn with ``--proxy-headers --forwarded-allow-ips=*``
        # in compose AND require the operator to opt every exempt IP in.
        if ip in self._exempt_ips:
            return await call_next(request)
        # MT-501: collapse IPv6 to /64 so an attacker with one prefix
        # cannot spread across 2^64 buckets and trivially bypass the
        # global cap. IPv4 is left as /32 to keep NAT-shared users
        # working.
        bucket_key = _collapse_ip_for_quota(ip)
        now = time.time()

        # MT-215: Redis-first when configured; degrade to in-memory on
        # any failure so the request still serves (the cap may then be
        # per-replica, but a Redis blip cannot 503 the whole API).
        count: int = -1
        oldest_ts: float | None = None
        if self._backend == "redis":
            count, oldest_ts = await _redis_global_limit_check(
                f"ratelimit:ip:{bucket_key}",
                now,
            )
        if count < 0:
            count, oldest_ts = self._memory_check_and_add(bucket_key, now)
            if self._backend == "redis":
                logger.debug(
                    "rate_limit.degraded backend=memory bucket=%s",
                    bucket_key,
                )

        # ``count`` is the post-add count. Both Redis and memory
        # branches add the timestamp first, then evaluate the cap.
        if count > self.per_minute:
            if oldest_ts is not None:
                reset = int(oldest_ts + _WINDOW_SECONDS)
            else:
                reset = int(now + _WINDOW_SECONDS)
            retry_after = max(reset - int(now), 1)
            return JSONResponse(
                {"detail": "rate limit exceeded", "retry_after": retry_after},
                status_code=429,
                headers={
                    "X-RateLimit-Limit": str(self.per_minute),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(reset),
                    "Retry-After": str(retry_after),
                },
            )

        remaining = max(self.per_minute - count, 0)
        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(self.per_minute)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        response.headers["X-RateLimit-Reset"] = str(int(now + _WINDOW_SECONDS))
        return response

    def _memory_check_and_add(
        self,
        bucket_key: str,
        now: float,
    ) -> tuple[int, float | None]:
        """Mirror Redis pipeline shape against the in-memory window.

        Returns ``(post_add_count, oldest_ts)`` so the caller treats
        memory + Redis identically.
        """
        window = self._windows[bucket_key]
        cutoff = now - _WINDOW_SECONDS
        while window and window[0] < cutoff:
            window.popleft()
        window.append(now)
        oldest_ts = window[0] if window else None
        return (len(window), oldest_ts)


class _EmailIn(BaseModel):
    """Minimal pydantic shape used by ``per_email_limiter``."""

    email: str


async def _redis_limit_check(
    key: str,
    now: float,
) -> tuple[int, float | None]:
    """Return ``(post_add_count, oldest_ts)`` from a Redis ZSET probe.

    Returns ``(-1, None)`` when Redis is unavailable so the caller
    falls back to the in-memory limiter without leaking a connection
    error. ``oldest_ts`` is the score of the oldest member still inside
    the window — the caller derives ``retry_after_s`` from it (window
    head + window length − now). ``None`` when the window is empty
    after the trim (caller falls back to the full window length).
    """
    try:
        from core.cache.redis_helper import cache as _cache
    except Exception:
        return (-1, None)
    if _cache.client is None or not _cache.connected:
        # First-touch: try to connect once. If that fails the caller
        # falls back to the in-memory window for this request.
        try:
            await _cache.connect()
        except Exception:
            return (-1, None)
        if _cache.client is None or not _cache.connected:
            return (-1, None)
    try:
        pipe = _cache.client.pipeline()
        # Trim the window first so the count we read includes only
        # recent requests, then insert the current timestamp and let
        # the key auto-expire shortly after the window closes.
        pipe.zremrangebyscore(key, 0, now - _EMAIL_WINDOW_SECONDS)
        pipe.zadd(key, {f"{now:.6f}": now})
        pipe.zcard(key)
        pipe.expire(key, _EMAIL_WINDOW_SECONDS + 60)
        # P1-auth: ``zrange ... withscores`` returns the oldest member
        # so we can compute a precise retry-after instead of the worst-
        # case full-window value. ``ZRANGEBYSCORE`` would also work but
        # the ``zrange/withscores`` shape is one round-trip and matches
        # the Redis 6+ default cluster-friendly call.
        pipe.zrange(key, 0, 0, withscores=True)
        _, _, count, _, oldest = await pipe.execute()
    except Exception as exc:
        logger.warning("rate_limit.redis_unavailable err=%s", exc)
        return (-1, None)
    oldest_ts: float | None = None
    if oldest:
        # ``zrange withscores`` returns ``[(member, score), ...]``;
        # the score IS our timestamp. Tolerate string scores from
        # legacy ``redis-py`` versions (decoded as float on parse).
        try:
            oldest_ts = float(oldest[0][1])
        except (TypeError, ValueError, IndexError):
            oldest_ts = None
    return (int(count), oldest_ts)


def _memory_limit_check(
    key: str,
    now: float,
) -> tuple[int, float | None]:
    """In-memory bounded-LRU fallback. Returns ``(count, oldest_ts)``."""
    cutoff = now - _EMAIL_WINDOW_SECONDS
    window = _email_windows.get(key)
    if window is None:
        # Bound the dict — evict the oldest key when the cap is reached
        # so a random-email attacker cannot grow RAM forever.
        if len(_email_windows) >= _EMAIL_FALLBACK_MAX_KEYS:
            _email_windows.popitem(last=False)
        window = deque()
        _email_windows[key] = window
    else:
        # Touch the LRU bookkeeping so live keys stay hot.
        _email_windows.move_to_end(key)
    while window and window[0] < cutoff:
        window.popleft()
    window.append(now)
    # Oldest is window[0] when present (the caller derives retry-after
    # from ``oldest + WINDOW - now``); ``None`` after a fresh window so
    # the caller falls back to the full window length.
    oldest_ts = window[0] if window else None
    return (len(window), oldest_ts)


def _retry_after_seconds(
    oldest_ts: float | None,
    now: float,
    window_seconds: int,
) -> int:
    """Return seconds the caller must wait before the cap relaxes.

    Args:
        oldest_ts: Score of the oldest member still inside the sliding
            window, or ``None`` when the window is empty (caller falls
            back to the full window length — defensive).
        now: Current epoch second.
        window_seconds: Length of the sliding window in seconds.

    Returns:
        Integer seconds, floored at 1 so the client always gets an
        actionable value (a 0-second hint is misleading and looks like
        "try immediately"). Ceiled at ``window_seconds`` so a clock
        skew that drove ``oldest_ts > now`` still hands a sane value.
    """
    if oldest_ts is None:
        return window_seconds
    delta = (oldest_ts + window_seconds) - now
    if delta <= 0:
        return 1
    return min(int(delta) + 1, window_seconds)


async def per_email_limiter(payload: _EmailIn) -> None:
    """Cap magic-link sends per canonical mailbox at 5 / hour (MT-02 + MT-65).

    Canonicalises the email so plus-tag (``first.last+tag@gmail.com``) and
    dot (``f.i.r.s.t.last@gmail.com``) variants share a quota bucket. Prefers a
    Redis sorted-set window so the cap survives multi-replica deploys;
    falls back to a bounded in-memory LRU when Redis is unavailable
    (single-replica dev, brief Redis outage). The fallback caps total
    keys so a random-email flood cannot leak RAM.

    Raises:
        AuthRateLimitedError: 429 with a precise ``retry_after_s``
            hint (rounded up to the nearest second) when the caller
            exceeds 5 sends per hour. The handler in :mod:`api.main`
            flattens the exception into the documented
            ``{"detail": "...", "retry_after_s": N}`` body.
    """
    key = _normalize_email_for_quota(payload.email or "")
    if not key:
        return
    now = time.time()
    redis_count, redis_oldest = await _redis_limit_check(
        f"auth:link:{key}",
        now,
    )
    if redis_count >= 0:
        # Redis added the timestamp already; we only need to reject if
        # the post-add count crossed the cap.
        if redis_count > _EMAIL_LIMIT:
            retry_after_s = _retry_after_seconds(
                redis_oldest,
                now,
                _EMAIL_WINDOW_SECONDS,
            )
            logger.info(
                "auth.login.rate_limited bucket=email key_hash=%s retry_after_s=%s",
                key[:12],
                retry_after_s,
            )
            raise AuthRateLimitedError(
                "Too many magic-link requests; try later.",
                retry_after_s=retry_after_s,
                bucket="email",
            )
        return
    # Fallback: in-memory window. Same semantics — append-then-check so
    # the caller is rejected when the cap is exceeded.
    mem_count, mem_oldest = _memory_limit_check(key, now)
    if mem_count > _EMAIL_LIMIT:
        retry_after_s = _retry_after_seconds(
            mem_oldest,
            now,
            _EMAIL_WINDOW_SECONDS,
        )
        logger.info(
            "auth.login.rate_limited bucket=email key_hash=%s retry_after_s=%s",
            key[:12],
            retry_after_s,
        )
        raise AuthRateLimitedError(
            "Too many magic-link requests; try later.",
            retry_after_s=retry_after_s,
            bucket="email",
        )


# ---------------------------------------------------------------------------
# MT-183 — per-IP cap on /auth/login (paired with per_email_limiter).
# ---------------------------------------------------------------------------


async def _redis_ip_login_check(
    key: str,
    now: float,
) -> tuple[int, float | None]:
    """Return ``(count, oldest_ts)`` from Redis; ``(-1, None)`` when offline."""
    try:
        from core.cache.redis_helper import cache as _cache
    except Exception:
        return (-1, None)
    if _cache.client is None or not _cache.connected:
        try:
            await _cache.connect()
        except Exception:
            return (-1, None)
        if _cache.client is None or not _cache.connected:
            return (-1, None)
    try:
        pipe = _cache.client.pipeline()
        pipe.zremrangebyscore(key, 0, now - _IP_LOGIN_WINDOW_SECONDS)
        pipe.zadd(key, {f"{now:.6f}": now})
        pipe.zcard(key)
        pipe.expire(key, _IP_LOGIN_WINDOW_SECONDS + 60)
        pipe.zrange(key, 0, 0, withscores=True)
        _, _, count, _, oldest = await pipe.execute()
    except Exception as exc:
        logger.warning("rate_limit.ip_login_redis_unavailable err=%s", exc)
        return (-1, None)
    oldest_ts: float | None = None
    if oldest:
        try:
            oldest_ts = float(oldest[0][1])
        except (TypeError, ValueError, IndexError):
            oldest_ts = None
    return (int(count), oldest_ts)


def _memory_ip_login_check(
    key: str,
    now: float,
) -> tuple[int, float | None]:
    """Bounded-LRU fallback for the IP-login window."""
    cutoff = now - _IP_LOGIN_WINDOW_SECONDS
    window = _ip_login_windows.get(key)
    if window is None:
        if len(_ip_login_windows) >= _IP_LOGIN_FALLBACK_MAX_KEYS:
            _ip_login_windows.popitem(last=False)
        window = deque()
        _ip_login_windows[key] = window
    else:
        _ip_login_windows.move_to_end(key)
    while window and window[0] < cutoff:
        window.popleft()
    window.append(now)
    oldest_ts = window[0] if window else None
    return (len(window), oldest_ts)


async def per_ip_login_limiter(request: Request) -> None:
    """Cap /auth/login at 20 / hour per client IP (MT-183).

    Pairs with :func:`per_email_limiter` so an enumerator distributing
    one request per address from a single IP still trips a bucket. The
    IP is read from ``request.client.host`` — uvicorn rewrites that
    from ``X-Forwarded-For`` when launched with ``--proxy-headers``.

    Raises:
        AuthRateLimitedError: 429 with ``retry_after_s`` hint when the
            caller exceeds 20 sends per hour.
    """
    # MT-502: trust XFF only when the peer is in the proxy allowlist.
    ip = _resolve_client_ip(request) or "unknown"
    if ip in {"unknown", "testclient"}:
        return
    # MT-501: collapse to /64 so the per-IP cap actually applies to a
    # single IPv6 customer's prefix, not 2^64 free-floating buckets.
    bucket_key = _collapse_ip_for_quota(ip)
    now = time.time()
    redis_count, redis_oldest = await _redis_ip_login_check(
        f"auth:login:ip:{bucket_key}",
        now,
    )
    if redis_count >= 0:
        if redis_count > _IP_LOGIN_LIMIT:
            retry_after_s = _retry_after_seconds(
                redis_oldest,
                now,
                _IP_LOGIN_WINDOW_SECONDS,
            )
            logger.info(
                "auth.login.rate_limited bucket=ip key_hash=%s retry_after_s=%s",
                bucket_key[:12],
                retry_after_s,
            )
            raise AuthRateLimitedError(
                "Too many login attempts from this network; try later.",
                retry_after_s=retry_after_s,
                bucket="ip",
            )
        return
    mem_count, mem_oldest = _memory_ip_login_check(bucket_key, now)
    if mem_count > _IP_LOGIN_LIMIT:
        retry_after_s = _retry_after_seconds(
            mem_oldest,
            now,
            _IP_LOGIN_WINDOW_SECONDS,
        )
        logger.info(
            "auth.login.rate_limited bucket=ip key_hash=%s retry_after_s=%s",
            bucket_key[:12],
            retry_after_s,
        )
        raise AuthRateLimitedError(
            "Too many login attempts from this network; try later.",
            retry_after_s=retry_after_s,
            bucket="ip",
        )


def _reset_email_limiter() -> None:
    """Test helper — wipe the in-memory window state.

    Redis state expires on its own via TTL, but tests that exercise the
    Redis path should also flush the relevant keys directly.
    """
    _email_windows.clear()
    _ip_login_windows.clear()
