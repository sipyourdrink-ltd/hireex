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
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from jose import JWTError, jwt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from api.dependencies import get_db
from core.admin.ultra_admin import is_ultra_admin_email
from core.auth.sessions import is_revoked, record_session
from core.config import Settings, get_settings
from core.db.models import User
from core.db.rls import pg_admin_rls_scope, set_session_user
from core.llm.errors import LLMBlockedDuringImpersonationError
from core.llm.impersonation import set_admin_tool_actor, set_impersonation_actor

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


async def _reject_if_operator_deactivated(session: AsyncSession, user_id: Any) -> None:
    """Block sign-in when an operator deactivated or scheduled deletion for the user.

    Runs before ``set_session_user`` stamps the caller's RLS context. On
    PostgreSQL, wraps the lookup in :func:`pg_admin_rls_scope` so it works under
    a ``NOBYPASSRLS`` runtime role without relying on ``BYPASSRLS``, and fails
    closed (HTTP 503) on any database error so a deactivated user can never slip
    through. Lightweight in-memory session doubles without ``get_bind`` /
    ``begin_nested`` are skipped safely.
    """
    from sqlalchemy import text as _sa_text

    get_bind = getattr(session, "get_bind", None)
    if not callable(get_bind) or not callable(getattr(session, "begin_nested", None)):
        return
    try:
        bind = get_bind()
    except Exception:
        return
    if bind is None:
        return

    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    is_pg = dialect_name == "postgresql"
    uid_param = user_id if is_pg else user_id.hex

    try:
        if is_pg:
            async with pg_admin_rls_scope(session):
                admin_state = (
                    await session.execute(
                        _sa_text(
                            "SELECT deactivated_at, pending_delete_at "
                            "FROM user_admin_states WHERE user_id = :uid"
                        ),
                        {"uid": uid_param},
                    )
                ).first()
        else:
            async with session.begin_nested():
                admin_state = (
                    await session.execute(
                        _sa_text(
                            "SELECT deactivated_at, pending_delete_at "
                            "FROM user_admin_states WHERE user_id = :uid"
                        ),
                        {"uid": uid_param},
                    )
                ).first()
    except Exception as exc:
        if not is_pg and "no such table" in str(exc).lower():
            logger.debug("auth.user_admin_states_table_unavailable")
            return
        logger.warning("auth.operator_state_check_failed err=%s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Unable to verify account status.",
        ) from exc

    if admin_state is not None and (
        admin_state[0] is not None or admin_state[1] is not None
    ):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Account deactivated.",
            headers=AUTH_INVALID_MARKER,
        )


async def _pg_stamp_sign_in_identity(
    session: AsyncSession, email: str
) -> tuple[bool, UUID]:
    """Stamp the RLS identity for the verified sign-in email (B21-3).

    PostgreSQL only. Finds the id of the one user whose email matches the
    verified token claim, inside :func:`pg_admin_rls_scope` for that single
    ``SELECT id`` statement (no ``BYPASSRLS`` role, no other rows read). The
    id is then stamped with :func:`set_session_user` as a NON-admin, so the
    ORM load, the ``last_active_at`` update and the ``user_sessions`` insert
    run under the user's own RLS identity. When no row exists, a fresh id is
    generated and stamped so the new-user insert passes the ``users``
    ``WITH CHECK`` policy. The caller re-stamps the final identity later.

    Returns ``(stamped, user_id)``. ``stamped`` is ``False`` on non-PostgreSQL
    backends and lightweight session doubles, where nothing is done. Any
    database error fails closed with HTTP 503.
    """
    from sqlalchemy import text as _sa_text

    new_id = uuid4()
    get_bind = getattr(session, "get_bind", None)
    if not callable(get_bind) or not callable(getattr(session, "begin_nested", None)):
        return False, new_id
    try:
        bind = get_bind()
    except Exception:
        return False, new_id
    if getattr(getattr(bind, "dialect", None), "name", "") != "postgresql":
        return False, new_id

    try:
        async with pg_admin_rls_scope(session):
            existing_id = (
                await session.execute(
                    _sa_text("SELECT id FROM users WHERE email = :email"),
                    {"email": email},
                )
            ).scalar_one_or_none()
        user_id = existing_id if existing_id is not None else new_id
        await set_session_user(session, user_id, is_admin=False)
    except Exception as exc:
        logger.warning("auth.sign_in_identity_stamp_failed err=%s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Unable to verify account status.",
        ) from exc
    return True, user_id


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
    if settings.auth.local_single_user:
        # No impersonation in a lite install: the request runs as its one
        # local user, so no stale impersonation marker may stay set.
        set_impersonation_actor(None)
        set_admin_tool_actor(None)
        return await _local_single_user(session, settings)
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
    # B21-3: under a NOBYPASSRLS runtime role the ``users`` policies hide
    # every row until ``app.current_user_id`` is stamped, so the lookup
    # below would miss an existing user and the auto-create would be
    # rejected. Resolve the verified email to its id first and stamp that
    # id (non-admin) before loading the row.
    pg_identity_stamped, pg_user_id = await _pg_stamp_sign_in_identity(session, email)
    result = await session.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()
    if user is None:
        meta = claims.get("user_metadata") or {}
        user = User(
            email=email,
            display_name=meta.get("name") if isinstance(meta, dict) else None,
        )
        if pg_identity_stamped:
            # The RLS context already carries this id, so the insert
            # satisfies the users WITH CHECK policy.
            user.id = pg_user_id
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
    # Operator deactivation or pending deletion blocks sign-in while keeping data intact.
    await _reject_if_operator_deactivated(session, user.id)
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
    if pg_identity_stamped:
        # B21-3: the commit may hand the connection back to the pool (which
        # discards RLS state), so re-stamp the same non-admin identity before
        # the refresh reads the users row again.
        await set_session_user(session, user.id, is_admin=False)
    await session.refresh(user)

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
    # so the route body never lands on a half-impersonated session.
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
        # MT-518: single transactional block — stamp RLS + write audit.
        # Failure rolls back
        # the audit insert AND the RLS stamp before raising 500; the
        # route body never sees an inconsistent session.
        from core.admin import write_audit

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
        # Model calls in this request would spend the target's own key:
        # the backend layer refuses them while this marker is set.
        set_impersonation_actor(real_actor.id)
        set_admin_tool_actor(None)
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
    set_impersonation_actor(None)
    set_admin_tool_actor(None)
    return user


async def _local_single_user(session: AsyncSession, settings: Settings) -> User:
    """Resolve the one local user of a lite install (no token, no auth service).

    The row is created on first use and is the admin of its own instance.
    The RLS context is stamped exactly as for a token-authenticated user.
    When two first requests race (the web UI loads several API calls at
    once on a fresh install), the one that loses the insert reads the row
    the other created instead of failing.
    """
    email = settings.auth.local_user_email.strip().lower()
    user = (
        await session.execute(select(User).where(User.email == email))
    ).scalar_one_or_none()
    if user is None:
        user = User(email=email, display_name="Owner", is_admin=True)
        session.add(user)
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            user = (
                await session.execute(select(User).where(User.email == email))
            ).scalar_one()
    user.last_active_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(user)
    await set_session_user(session, user.id, is_admin=bool(user.is_admin))
    return user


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
        mark_admin_tool(real_actor)
        return user
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin only.")
    mark_admin_tool(user)
    return user


def admin_identities(actor: Any) -> tuple[str, ...]:
    """Return the acting admin's own account identifiers (id, e-mail)."""
    return tuple(
        str(value)
        for value in (getattr(actor, "id", None), getattr(actor, "email", None))
        if value
    )


def mark_admin_tool(actor: Any) -> None:
    """Mark this request as an admin tool acting for ``actor`` only.

    From here on, model work in the request (and anything it spawns in
    the same context) may run only for the admin's own account; the
    backend refuses any other user's key with
    :class:`core.llm.errors.LLMBlockedForAdminToolError`.
    """
    set_admin_tool_actor(admin_identities(actor))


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


async def forbid_llm_during_impersonation(
    user: Annotated[User, Depends(get_current_user)],
) -> User:
    """403 on routes that call or queue a model while an admin impersonates.

    Every model call for a user runs on that user's own provider key, so
    an impersonating admin must not trigger one. ``_real_user`` is set by
    :func:`get_current_user` only after the impersonation cookie passed the
    ultra-admin gate. The error maps to 403
    ``{"kind": "llm_blocked_during_impersonation"}`` in ``api.main``.
    Routes that queue background work rely on this check: the queued job
    runs outside the request and cannot see the request marker.
    """
    real_actor = getattr(user, "_real_user", None)
    if real_actor is not None:
        raise LLMBlockedDuringImpersonationError(
            user_id=user.id,
            actor_id=getattr(real_actor, "id", None),
        )
    return user


# MT-04 alias used by api/routes/{score,rescore}.py — keeps signature short.
CurrentUser = Annotated[User, Depends(get_current_user)]
