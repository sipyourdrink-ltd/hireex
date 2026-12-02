"""FastAPI deps for user identification + role gating (MT-02 + MT-21).

``get_current_user`` reads a JWT from the ``Authorization: Bearer …``
header **or** the ``hireex-session`` HttpOnly cookie (cookie wins for
browser-driven flows; header path is the curl / CLI fallback). It
verifies the token against ``settings.auth.jwt_secret`` (HS256, same
value as GoTrue's ``GOTRUE_JWT_SECRET``), upserts the matching
``users`` row by email, and stamps ``last_active_at``.

MT-69: every 401 raised here carries a ``x-auth-result: invalid``
response header. The edge middleware (``web/middleware.ts``) reads
this marker to decide whether to delete the session cookie on a
``/auth/session`` probe failure: present → definitive, drop cookie;
absent (transient 5xx, rate-limit, network blip) → keep cookie so
the next request can re-validate. Without the marker the middleware
fell back to "delete on any non-2xx", which turned every transient
blip into a forced /login bounce.

MT-16 also lazily provisions an OpenRouter per-user API key on the
first authenticated request — fail-soft so an OR outage cannot block
login. The key handle lands in ``users.openrouter_key_id`` /
``openrouter_key_hash``; subsequent requests skip the provision call
because the column is non-NULL.

MT-21 layers session tracking on top: every verified token is
projected into a ``user_sessions`` row keyed by its ``jti`` claim
(``record_session``), and any token whose row is marked
``revoked_at IS NOT NULL`` is rejected with 401 (``is_revoked``) —
this is the JWT kill-switch consumed by ``POST /auth/logout`` and the
admin "revoke all" route.

MT-24 also stamps the RLS session context on the resolved session
before returning. Postgres-level policies on user-scoped tables read
``app.current_user_id`` / ``app.current_user_is_admin`` to gate row
visibility; setting them here (after the upsert COMMIT, before the
route body runs) is the only place we have both the session and the
user identity in scope. MT-63: the stamp is session-scoped
(``is_local=false``) so any commit the route body issues cannot blank
it; ``api.dependencies.get_db`` clears the vars in its finally-block
before the connection returns to the pool.

``require_admin`` gates admin-only routes (`is_admin = TRUE`). The
plan-gating dep (``require_plan``) and daily-cap dep (``consume_cap``)
live in :mod:`api.deps.plans` — MT-08 owns those; the old stub that
used to live here was deleted to remove the footgun import.
"""

from __future__ import annotations

from datetime import UTC, datetime
import logging
from typing import Annotated

from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from jose import JWTError, jwt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from api.dependencies import get_db
from core.admin.ultra_admin import is_ultra_admin_email
from core.auth.sessions import is_revoked, record_session
from core.config import Settings, get_settings
from core.db.engine import lock_scope
from core.db.models import User
from core.db.rls import set_session_user

logger = logging.getLogger(__name__)

# Forward-declared so module-level type aliases below can reference it.
# (The actual coroutine is defined further down.)
__all__ = [
    "AUTH_INVALID_MARKER",
    "CurrentUser",
    "extract_token",
    "get_current_user",
    "require_admin",
    "require_engine_room_writes",
]


# MT-69: header the edge middleware reads to distinguish a definitive
# "this token is bad" 401 from a transient probe failure. Only the
# definitive case warrants deleting the user's session cookie.
AUTH_INVALID_MARKER: dict[str, str] = {"x-auth-result": "invalid"}


def extract_token(authz: str | None, cookie_val: str | None) -> str | None:
    """Pick the bearer token from cookie (preferred) or Authorization header.

    Args:
        authz: The raw ``Authorization`` header value, if any.
        cookie_val: The raw ``hireex-session`` cookie value, if any.

    Returns:
        The bearer token string with surrounding whitespace stripped, or
        ``None`` when neither source carries a usable token. The cookie
        wins by design — browser flows always carry both header and
        cookie if a developer tool injects one, and the cookie is the
        canonical session vehicle.
    """
    if cookie_val:
        return cookie_val.strip() or None
    if authz and authz.lower().startswith("bearer "):
        return authz.split(" ", 1)[1].strip() or None
    return None


# Legacy module-private alias so internal call sites do not break during
# the rename window. New code should use :func:`extract_token`.
_extract_token = extract_token


def _client_ip(request: Request) -> str | None:
    """Return the best-effort client IP for audit purposes.

    MT-502: honour ``X-Forwarded-For`` (left-most hop) ONLY when the
    connecting peer is in :attr:`AuthSettings.trusted_proxy_cidrs`.
    Pre-fix the helper trusted the header verbatim and an attacker
    could forge ``user_sessions.ip`` to point at any address. Falls
    back to ``request.client.host`` (the raw connecting peer) when
    the trust list is empty or the peer is not on it.
    """
    from api.middleware.rate_limiter import (
        _resolve_client_ip,  # local import — cycle safe
    )

    ip = _resolve_client_ip(request)
    return ip or None


async def get_current_user(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
    hireex_session: Annotated[
        str | None,
        Cookie(alias="hireex-session"),
    ] = None,
    # MT-188: prefer the prefixed cookie when the operator has unset the
    # cookie domain (host-only scope). The browser refuses to set a
    # ``__Host-`` cookie with a Domain attribute, so this name only
    # appears on the host-only deploy. Both names are read so a rolling
    # rename does not invalidate live sessions.
    host_hireex_session: Annotated[
        str | None,
        Cookie(alias="__Host-hireex-session"),
    ] = None,
    hireex_impersonate: Annotated[
        str | None,
        Cookie(alias="hireex-impersonate"),
    ] = None,
    host_hireex_impersonate: Annotated[
        str | None,
        Cookie(alias="__Host-hireex-impersonate"),
    ] = None,
) -> User:
    """Resolve the authenticated user from JWT + upsert the local row.

    Args:
        request: The incoming HTTP request — used to capture client IP
            and User-Agent for the ``user_sessions`` audit row.
        session: Per-request ``AsyncSession``.
        settings: Cached app settings (auth.jwt_secret, etc).
        authorization: Optional ``Authorization: Bearer …`` header.
        hireex_session: Optional ``hireex-session`` HttpOnly cookie.
        hireex_impersonate: Optional ``hireex-impersonate`` HttpOnly cookie
            carrying the target UUID; honoured only for ultra-admins (MT-43).

    Returns:
        The hydrated ``User`` row (newly upserted on first sight). When
        impersonation is active the result is the *target* user; the real
        actor is attached as ``_real_user`` for middleware warnings.

    Raises:
        HTTPException: 401 on missing / invalid / email-less / revoked
            token.
    """
    # MT-188: prefer the prefixed name when present (host-only deploy);
    # fall back to the legacy name during the rollout window so
    # in-flight sessions don't get bounced.
    token = extract_token(
        authorization,
        host_hireex_session or hireex_session,
    )
    if not token:
        # MT-69: every "definitively invalid" 401 carries the marker so
        # the edge middleware deletes the cookie (versus keeping it on
        # transient upstream failures that lack the marker).
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Missing session.",
            headers=AUTH_INVALID_MARKER,
        )
    cfg = settings.auth
    try:
        claims = jwt.decode(
            token,
            cfg.jwt_secret,
            algorithms=["HS256"],
            options={
                "verify_aud": False,  # GoTrue sets aud="authenticated"
                "leeway": cfg.jwt_leeway_seconds,
            },
        )
    except JWTError as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid session.",
            headers=AUTH_INVALID_MARKER,
        ) from exc
    email = (claims.get("email") or "").strip().lower()
    if not email:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Token missing email claim.",
            headers=AUTH_INVALID_MARKER,
        )
    # Kill-switch (MT-21): a revoked JWT is rejected even when the
    # signature is still valid. Done BEFORE the user upsert so a
    # revoked token cannot poke the users.last_active_at side-channel.
    jwt_id = (claims.get("jti") or "").strip()
    if jwt_id and await is_revoked(session, jwt_id):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Session revoked.",
            headers=AUTH_INVALID_MARKER,
        )
    result = await session.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()
    if user is None:
        meta = claims.get("user_metadata") or {}
        user = User(
            email=email,
            display_name=meta.get("name") if isinstance(meta, dict) else None,
        )
        session.add(user)
        await session.flush()
    # MT-27: soft-deleted accounts (RGDP tombstones) cannot re-authenticate.
    # Done BEFORE record_session / set_session_user so a deleted user
    # never gets a fresh user_sessions row, and BEFORE last_active_at
    # so the audit story stays clean ("logged out" really means
    # "stopped touching the system" once the row is tombstoned).
    if getattr(user, "deleted_at", None) is not None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Account deleted.",
            headers=AUTH_INVALID_MARKER,
        )
    user.last_active_at = datetime.now(UTC)
    # Project the JWT into user_sessions so logout / admin-revoke can
    # flip it later. Tokens without a ``jti`` (older issuers, custom
    # CLI tokens) gracefully skip session tracking — they are still
    # accepted but cannot be revoked individually.
    if jwt_id:
        exp = claims.get("exp")
        if exp is not None:
            expires_at = datetime.fromtimestamp(int(exp), tz=UTC)
            await record_session(
                session,
                jwt_id=jwt_id,
                user_id=user.id,
                expires_at=expires_at,
                ip=_client_ip(request),
                user_agent=request.headers.get("user-agent"),
            )
    await session.commit()
    await session.refresh(user)

    # MT-16 + MT-46 + MT-80 + MT-413: lazily ensure the OR per-user key
    # is set, valid, and unique. ``_ensure_openrouter_key`` is the single
    # source of truth — it (a) takes the per-user advisory lock, (b)
    # re-reads the row inside the lock, (c) GET-validates the stored key
    # against OR (so a cleanup-script tombstone or a manual revoke does
    # NOT silently mint a fresh duplicate), (d) adopts an existing OR
    # key under the user's label when the row is NULL, and only (e)
    # POSTs a new key as a last resort.
    await _ensure_openrouter_key(session, user)

    # MT-43 + MT-64 + MT-518: honour the impersonation cookie when the
    # REAL actor is an ultra-admin. Resolve the cookie BEFORE stamping
    # the RLS context so the runtime session is stamped exactly ONCE
    # with the final identity (the target on a successful swap, the real
    # actor otherwise). Pre-MT-518 the dep stamped the real actor first
    # and then re-stamped the target on swap — every early-return /
    # failure path between the two stamps left the session attached to
    # whichever uid the failure caught. Single-stamp closes that gap.
    #
    # The audit-write + RLS stamp now run inside one atomic try/except:
    # any exception rolls the partial work back and re-raises as a 500
    # so the route body never lands on a half-impersonated session. The
    # impersonation marker rides on a process-wide ContextVar (via
    # :func:`core.billing.impersonation.set_impersonating`) so any
    # helper that opens a NEW ``get_session()`` (e.g. ``consume_call``
    # in :mod:`core.billing.wallet`) sees the flag — pre-MT-518 it
    # only lived on ``session.info`` / a Python attribute and either
    # surface vanished the moment a fresh ORM object or session
    # appeared. The auth dep does not reset the token: the request
    # finishes, the dep yields, and the ContextVar pops on its own.
    #
    # MT-503: prefer the prefixed cookie when present (host-only deploy);
    # fall back to the bare name during the rolling-rename window so a
    # mid-deploy session keeps working. Mirrors the host_hireex_session /
    # hireex_session pair handling above.
    #
    # MT-503 follow-up (2026-04-30): the gate used to read
    # ``user.is_ultra_admin`` (DB row) verbatim. Per MT-130 the env
    # allowlist (``settings.admin.ultra_admins``) is the SOLE authority
    # for ultra-admin power; the row is a *stale mirror* set on first
    # login and not re-synced when the allowlist changes. The writing
    # route (``users_impersonate``) gates on the env allowlist via
    # ``require_ultra_admin``, so the cookie can land for an actor
    # whose DB row never got the mirror flip (fresh deploy, missed
    # backfill, replication lag). When the consumer side checks the
    # row, it silently ignores the cookie and the operator stays as
    # themselves after the post-set redirect — exactly what MT-503
    # was supposed to prevent. Reading the env allowlist here aligns
    # both sides on one source of truth and makes the cookie consume
    # in lockstep with the route that wrote it.
    impersonate_cookie = host_hireex_impersonate or hireex_impersonate
    target_row: User | None = None
    invalid_impersonate_cookie = False
    actor_is_ultra_admin = is_ultra_admin_email(
        user.email,
        settings.admin.ultra_admins,
    )
    if impersonate_cookie and actor_is_ultra_admin:
        from uuid import UUID as _UUID

        try:
            target_uid = _UUID(impersonate_cookie.strip())
        except (ValueError, AttributeError):
            # MT-518: a malformed cookie used to log a length-only line
            # and silently fall through. We now also write an
            # ``impersonate_invalid`` audit row so the security log
            # is complete — the cookie is still NOT echoed back; only
            # its length is captured so a UUID-shaped probe cannot
            # leak into the GDPR-relevant trail.
            logger.warning(
                "impersonate.invalid_uuid cookie_len=%d",
                len(impersonate_cookie),
            )
            invalid_impersonate_cookie = True
        else:
            target_row = (
                await session.execute(select(User).where(User.id == target_uid))
            ).scalar_one_or_none()
            if target_row is None:
                logger.warning(
                    "impersonate.target_not_found uid=%s",
                    target_uid,
                )

    if target_row is not None:
        # MT-518: single transactional block — stamp RLS + write audit +
        # mark the request-scoped impersonation flag. Failure rolls back
        # the audit insert AND the RLS stamp before raising 500; the
        # route body never sees an inconsistent session.
        from core.admin import write_audit
        from core.billing.impersonation import set_impersonating

        real_actor = user
        target_row._real_user = real_actor  # type: ignore[attr-defined]
        try:
            await set_session_user(
                session,
                target_row.id,
                is_admin=bool(target_row.is_admin),
            )
            # MT-518: ``required=True`` makes a failing INSERT propagate
            # so the surrounding try/except catches it and rolls back —
            # MT-64's "audit must never block" semantics are preserved
            # for the legitimate case (the row lands), but a real DB
            # error no longer leaves the session attached to the target
            # uid with no audit trail.
            await write_audit(
                session,
                actor_user_id=str(real_actor.id),
                actor_email=getattr(real_actor, "email", None),
                action="impersonate_request",
                target=str(target_row.id),
                payload={
                    "route": request.url.path,
                    "method": request.method,
                    "ip": _client_ip(request),
                },
                required=True,
            )
            await session.commit()
        except Exception as exc:
            logger.exception(
                "impersonate.atomic_swap_failed actor=%s target=%s",
                real_actor.id,
                target_row.id,
            )
            await session.rollback()
            # Wipe the partially-stamped RLS context so a downstream
            # helper that re-uses this session reads under fail-closed
            # defaults instead of the target's identity.
            await set_session_user(
                session, real_actor.id, is_admin=bool(real_actor.is_admin)
            )
            raise HTTPException(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                "Impersonation request could not be authorised.",
            ) from exc
        # MT-518: set the request-scoped marker AFTER the commit so a
        # rollback path above never leaves the ContextVar set without
        # a matching audit row landing.
        set_impersonating()
        return target_row

    if invalid_impersonate_cookie:
        # MT-518: log the malformed-cookie attempt as an audit row so
        # the security log is complete. Best-effort: the cookie was
        # rejected anyway, so a flaky audit table must not 401 a
        # legitimate ultra-admin whose browser sent a corrupt cookie.
        try:
            from core.admin import write_audit

            await write_audit(
                session,
                actor_user_id=str(user.id),
                actor_email=getattr(user, "email", None),
                action="impersonate_invalid",
                target=None,
                payload={
                    "route": request.url.path,
                    "method": request.method,
                    "ip": _client_ip(request),
                    "cookie_len": len(impersonate_cookie or ""),
                },
            )
            await session.commit()
        except Exception:
            logger.exception(
                "impersonate.invalid_audit_failed actor=%s",
                user.id,
            )

    # MT-24 + MT-63: stamp the RLS session context on the runtime
    # session for the real actor. Uses ``is_local=false`` (session-
    # scoped) so any ``session.commit()`` the route body issues cannot
    # blank the vars mid-request. ``get_db``'s finally-block clears
    # them before the connection returns to the pool so a fresh
    # checkout never inherits the previous user's identity.
    await set_session_user(session, user.id, is_admin=bool(user.is_admin))
    return user


async def _persist_or_key_attrs(
    session: AsyncSession,
    *,
    user: User,
    key_hash: str,
    key_id: str,
) -> None:
    """UPDATE the user's ``openrouter_key_hash`` / ``openrouter_key_id``.

    Mirrors the values onto the in-memory row so any caller within
    the same request sees them without a re-fetch.

    MT-580: this used to call ``session.commit()`` directly. Under
    engine AUTOCOMMIT (pgbouncer) that's unsafe inside an outer
    ``lock_scope``: an internal commit would release the per-user
    advisory lock before the surrounding orchestrator finishes.
    Callers (``_ensure_openrouter_key``) now own the commit via the
    surrounding ``lock_scope`` block.
    """
    await session.execute(
        text(
            "UPDATE users "
            "   SET openrouter_key_hash = :kh, "
            "       openrouter_key_id   = :kid "
            " WHERE id = :uid",
        ).bindparams(kh=key_hash, kid=key_id, uid=user.id),
    )
    user.openrouter_key_hash = key_hash
    user.openrouter_key_id = key_id


async def _ensure_openrouter_key(
    session: AsyncSession,
    user: User,
) -> None:
    """Idempotent OR per-user key provisioning (MT-16 + MT-80 + MT-413).

    Sequence under one transaction-scoped advisory lock keyed on the
    user UUID hash:

    1. ``pg_advisory_xact_lock`` serialises every concurrent first-login
       wave for this user (sqlite fixtures fall through unlocked).
    2. Re-read ``openrouter_key_id`` + ``openrouter_key_hash`` INSIDE
       the lock — the second observer of a concurrent provision sees
       the freshly-written values and short-circuits.
    3. If a hash is stored, ``GET /keys/{hash}`` confirms the key is
       still alive on OR's side. 404 means the row points at a tombstone
       (cleanup script, manual revoke, OR migration); we fall through
       to step 4 instead of returning early — this is the MT-413 fix.
    4. If no live key, ``find_key_by_user`` paginates ``GET /keys`` for
       any matching label (canonical or legacy). When found we ADOPT
       it (write its hash/name to the row); when not found we mint a
       fresh one via the rate-limited wrapper.

    Failure modes are fail-soft: any OR outage logs a warning and the
    request proceeds without a per-user key (master key fallback).
    Provision-rate-limit (defence-in-depth ceiling shipped by MT-OR-LEAK)
    is also fail-soft — a regression in this idempotency guard cannot
    silently mint hundreds of orphan keys.

    MT-580: the lock + read + provision + persist sequence runs inside
    an explicit ``lock_scope`` so the advisory lock survives engine
    AUTOCOMMIT (pgbouncer pooler) — without that bracket the lock
    released after the very first statement and two concurrent
    ``/auth/callback`` requests on the same user both observed a NULL
    key and double-minted.
    """
    # Local import to avoid mandatory OR client dependency.
    try:
        from core.billing.openrouter import (
            OpenRouterManagementError,
            find_key_by_user,
            get_key,
        )
        from core.billing.openrouter_keys import (
            OpenRouterKeyCreateRateLimited,
            create_user_key_rate_limited,
        )
    except Exception:  # OR client missing — should not happen, but harmless
        logger.warning("openrouter.client_missing user_id=%s", user.id)
        return

    try:
        async with lock_scope(session):
            # MT-80 + MT-580: serialise concurrent first-login coroutines
            # on this user. Released atomically at the end of the
            # ``lock_scope`` block (COMMIT or ROLLBACK).
            try:
                await session.execute(
                    text(
                        "SELECT pg_advisory_xact_lock("
                        "  hashtextextended(CAST(:uid AS text), 0)"
                        ")",
                    ).bindparams(uid=user.id),
                )
            except Exception:
                # sqlite / non-PG fixture: no advisory lock; fall through.
                pass

            # Step 2: re-read inside the lock.
            # MT-584 follow-up (MT-700 root cause): bindparams(uid=str(...))
            # made asyncpg infer the parameter as VARCHAR, and Postgres
            # rejects ``uuid = varchar`` without an explicit cast. Pass
            # the UUID through verbatim so the binary protocol sends a
            # native uuid type. Symptom this masked: every /auth/session
            # probe 500'd, middleware fell back to the upstream probe,
            # got 500 again, decided "no session" and bounced the user
            # to /login?next=/onboarding immediately after a successful
            # callback verify.
            row = (
                await session.execute(
                    text(
                        "SELECT openrouter_key_id, openrouter_key_hash "
                        "  FROM users WHERE id = :uid",
                    ).bindparams(uid=user.id),
                )
            ).first()
            fresh_kid = row.openrouter_key_id if row is not None else None
            fresh_hash = row.openrouter_key_hash if row is not None else None

            # Step 3: validate liveness on OR for any pre-existing hash.
            if fresh_kid and fresh_hash:
                try:
                    live = await get_key(str(fresh_hash))
                except OpenRouterManagementError:
                    # Treat ambiguous OR errors as "still alive" so we
                    # never mint a duplicate on a transient 5xx — the
                    # row stays as-is and the next login retries the
                    # validation.
                    return
                except Exception:
                    logger.exception(
                        "openrouter.validate_unexpected user_id=%s",
                        user.id,
                    )
                    return
                if live is not None:
                    return  # Row is correct, key is alive — done.
                logger.warning(
                    "openrouter.row_points_at_tombstone user_id=%s "
                    "kid=%s — re-provisioning",
                    user.id,
                    str(fresh_kid),
                )
                # Fall through to adopt-or-mint.

            # Step 4a: adoption — does an OR key already exist for this user?
            try:
                existing = await find_key_by_user(user.id)
            except OpenRouterManagementError:
                logger.warning(
                    "openrouter.find_failed user_id=%s — falling back to master",
                    user.id,
                )
                return
            except Exception:
                logger.exception(
                    "openrouter.find_unexpected user_id=%s",
                    user.id,
                )
                return

            if existing is not None:
                adopted_hash = str(existing.get("hash") or "")
                adopted_label = str(existing.get("name") or "")
                if adopted_hash and adopted_label:
                    await _persist_or_key_attrs(
                        session,
                        user=user,
                        key_hash=adopted_hash,
                        key_id=adopted_label,
                    )
                    logger.info(
                        "openrouter.key.adopted user_id=%s hash=%s label=%s",
                        user.id,
                        adopted_hash[:12],
                        adopted_label,
                    )
                    return

            # Step 4b: mint fresh via the rate-limited wrapper.
            # Defence-in-depth so a regression in the idempotency guard
            # above cannot silently mint hundreds of orphan sub-keys
            # for the same user.
            try:
                result = await create_user_key_rate_limited(
                    user.id,
                    user.email,
                )
            except OpenRouterKeyCreateRateLimited:
                logger.exception(
                    "openrouter.provision_rate_limited user_id=%s — falling back",
                    user.id,
                )
                return
            except OpenRouterManagementError:
                logger.warning(
                    "openrouter.provision_failed user_id=%s — falling back to master",
                    user.id,
                )
                return
            except Exception:
                logger.exception(
                    "openrouter.provision_unexpected user_id=%s",
                    user.id,
                )
                return

            await _persist_or_key_attrs(
                session,
                user=user,
                key_hash=result.key_hash,
                key_id=result.label,
            )
    except Exception:
        # MT-16: provisioning is fail-soft — any DB-level failure
        # (rollback path or persist exception) must not propagate to
        # the request. ``lock_scope`` already rolled back the txn so
        # the row is clean; the next login retries.
        logger.exception(
            "openrouter.persist_failed user_id=%s",
            user.id,
        )


# Legacy alias kept so any test fixture that monkeypatched the old
# helper name continues to work; the body now delegates to the unified
# entry point.
async def _maybe_provision_openrouter_key(
    session: AsyncSession,
    user: User,
) -> None:
    """Backwards-compatible alias for :func:`_ensure_openrouter_key`."""
    await _ensure_openrouter_key(session, user)


async def require_admin(
    user: Annotated[User, Depends(get_current_user)],
) -> User:
    """403 unless the resolved user has ``is_admin = TRUE``.

    MT-935 follow-up: when impersonation is active, ``get_current_user``
    returns the TARGET row with ``_real_user`` attached as the real
    actor. The router-level dep on every ``/admin/*`` route would
    otherwise reject the operator's own ``POST /admin/users/impersonate/
    clear`` (the only in-app way out of the swap) because the target
    is typically a non-admin Free user. ``_real_user`` is set inside
    ``get_current_user`` itself — never user-supplied — and is only
    populated AFTER the impersonation cookie passed the env-allowlist
    gate at session resolution time, so trusting it here doesn't
    open a new attack surface.
    """
    real_actor = getattr(user, "_real_user", None)
    if real_actor is not None and getattr(real_actor, "is_admin", False):
        return user
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin only.")
    return user


async def require_engine_room_writes(
    user: Annotated[User, Depends(get_current_user)],
) -> User:
    """403 unless caller is admin (MT-335).

    Use on any endpoint that mutates global pipeline state — prompts,
    source toggles, proc lifecycle. Nerd Pack subscribers explicitly
    fail this gate so the operator's "look but don't touch" doctrine
    holds end-to-end. Admins (regular or ultra) always pass.

    Distinct from :func:`require_admin` only by intent: same predicate
    today, but the named helper keeps the call sites self-documenting
    so future reviewers know "this is the engine-room write boundary",
    not "any other admin tool".

    MT-935 follow-up: same impersonation-aware check as
    :func:`require_admin` — see that docstring for the security
    rationale.
    """
    real_actor = getattr(user, "_real_user", None)
    if real_actor is not None and (
        getattr(real_actor, "is_admin", False)
        or getattr(real_actor, "is_ultra_admin", False)
    ):
        return user
    if not (user.is_admin or getattr(user, "is_ultra_admin", False)):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Engine-room writes are admin-only.",
        )
    return user


# MT-04 alias used by api/routes/{score,rescore}.py — keeps signature short.
CurrentUser = Annotated[User, Depends(get_current_user)]
