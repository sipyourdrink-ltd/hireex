"""
Database engine and session management.

MT-24: two engine caches live side-by-side. The default
``get_engine`` / ``get_session`` pair connects as the runtime app role
(``app_user``) — RLS applies. The ``get_maintenance_engine`` /
``get_maintenance_session`` pair connects as the privileged role
(``app_admin``, ``BYPASSRLS``) and is used by the in-process
maintenance scheduler (MT-13) so retention sweeps can walk every
user's data without manually setting RLS context.
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
import json
import logging
import os
from pathlib import Path
import socket
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool, NullPool
from sqlmodel import SQLModel

from core.config import _default_user_id, get_settings_for_user

logger = logging.getLogger(__name__)

# Sonar S1192: SQLAlchemy URL prefix is repeated across runtime + maintenance
# engine boot paths (4 references); hoist for searchability and to keep the
# driver-swap touchpoint in one place.
_ASYNCPG_URL_PREFIX = "postgresql+asyncpg://"


# MT-580: pooler connections boot in AUTOCOMMIT (see ``get_engine``)
# which silently breaks ``pg_advisory_xact_lock`` /
# ``pg_try_advisory_xact_lock`` / ``SELECT … FOR UPDATE`` semantics —
# every statement is its own implicit transaction so the lock or row
# lock is released before the next statement runs. ``lock_scope``
# brackets a session in an explicit ``BEGIN``/``COMMIT`` so the lock's
# txn boundary matches the body's logical scope regardless of the
# engine isolation level. Idempotent: a no-op if the session already
# carries an active transaction (so callers can compose helpers).
@asynccontextmanager
async def lock_scope(
    session: AsyncSession,
) -> AsyncGenerator[AsyncSession, None]:
    """Run ``session`` body inside an explicit txn boundary.

    Wraps the body in ``BEGIN`` / ``COMMIT`` (or ``ROLLBACK`` on
    exception). On non-Postgres dialects (``sqlite`` test fixtures)
    we yield the session unchanged so the in-memory fixtures keep
    working.

    Args:
        session: Live :class:`AsyncSession` already bound to a
            connection.

    Yields:
        The same session, now with a guaranteed transaction frame
        for the duration of the ``async with`` block.
    """
    # Mock / stub session shims used in test fixtures rarely implement
    # ``get_bind`` / ``in_transaction`` or accept raw ``BEGIN``. Fall
    # through unchanged so callers can bracket bodies in ``lock_scope``
    # without hard-coding the production session shape.
    try:
        bind = session.get_bind() if hasattr(session, "get_bind") else None
    except Exception:
        yield session
        return
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect_name and dialect_name != "postgresql":
        # sqlite test fixtures: no advisory locks anyway, fall through.
        yield session
        return
    if not hasattr(session, "in_transaction"):
        # Non-SQLAlchemy stub (e.g. ``_N`` test mock) — fall through.
        yield session
        return
    try:
        already_in_txn = bool(session.in_transaction())
    except Exception:
        yield session
        return
    if already_in_txn:
        # Already inside an explicit txn (caller composed helpers);
        # the outer ``begin()`` owns the boundary.
        yield session
        return
    # MT-580: emit raw BEGIN/COMMIT instead of ``session.begin()`` so
    # we work even when the engine is in AUTOCOMMIT (asyncpg's
    # auto-BEGIN is suppressed; raw BEGIN is parsed by pgbouncer in
    # transaction mode and pins the connection for the duration).
    try:
        await session.execute(text("BEGIN"))
    except Exception:
        yield session
        return
    try:
        yield session
    except Exception:
        with suppress(Exception):
            await session.execute(text("ROLLBACK"))
        raise
    else:
        await session.execute(text("COMMIT"))


#
# NOTE:
# Asyncpg connections (and hence SQLAlchemy async engines) are tightly coupled to the
# event loop in which they were created. Re-using an engine across different event
# loops (e.g. when `asyncio.run()` is invoked multiple times in the same process or
# when Prefect executes tasks in separate loops) leads to the infamous
# "got Future attached to a different loop" RuntimeError. To avoid this, we keep a
# registry of engines keyed by the *identity* of the current running loop. Each
# loop gets its own dedicated engine instance while still allowing efficient
# caching within the loop.
#
# The overhead of creating a new engine is negligible compared to a failed write,
# and this strategy keeps the interface unchanged (callers still use
# `get_engine()`), while remaining safe in multi-loop scenarios.
#
_engines: dict[int, AsyncEngine] = {}
_maintenance_engines: dict[int, AsyncEngine] = {}
_global_engine: AsyncEngine | None = None  # kept for backward compatibility, unused
_engine_lock = asyncio.Lock()
_maintenance_engine_lock = asyncio.Lock()


async def test_dns_resolution(hostname: str) -> tuple[bool, str]:
    """
    Test if a hostname can be resolved using DNS.

    Args:
        hostname: The hostname to resolve

    Returns:
        Tuple of (success, error_message)
    """
    try:
        # Run DNS resolution in a thread to avoid blocking
        loop = asyncio.get_running_loop()
        ip_address = await loop.run_in_executor(None, socket.gethostbyname, hostname)
        logger.debug(f"DNS resolution successful for {hostname}: {ip_address}")
        return True, ""
    except socket.gaierror as e:
        return False, f"DNS resolution failed for {hostname}: {e}"


async def get_engine() -> AsyncEngine:
    """
    Get the SQLAlchemy async engine with improved connection pooling for 2025.

    Uses a global engine with proper async pooling to handle concurrent operations
    from multiple scripts/workers efficiently.

    Returns:
        AsyncEngine: The SQLAlchemy engine instance

    Raises:
        ConnectionError: If the database hostname cannot be resolved
    """
    # Create one engine per running event loop to avoid cross-loop issues
    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    async with _engine_lock:
        if loop_id in _engines:
            return _engines[loop_id]
        # MT-03: DB URL is process-global by design (single Postgres
        # instance for the whole tenant), so the engine intentionally
        # reads from the admin user's settings. Per-tenant DBs would
        # require a different approach (separate engine cache key).
        settings = get_settings_for_user(_default_user_id())

        # Ensure the URL uses the asyncpg driver
        db_url = settings.database.url
        if not db_url.startswith(_ASYNCPG_URL_PREFIX):
            # Replace postgresql:// with postgresql+asyncpg://
            db_url = db_url.replace("postgresql://", _ASYNCPG_URL_PREFIX)

        # Extract hostname from connection string for DNS check
        hostname = None
        is_pooler = False

        try:
            # Simple parsing - extract hostname between @ and : or /
            parts = db_url.split("@")
            if len(parts) > 1:
                hostname_part = parts[1].split(":")[0].split("/")[0]
                hostname = hostname_part
                logger.info(f"Database hostname extracted: {hostname}")

                # Check if this is a pooler connection
                is_pooler = "pooler" in hostname

                # Pooler connections work fine in IPv4 networks, so we'll keep using them
                if is_pooler:
                    logger.warning(f"Detected pooler in hostname: {hostname}")
                    logger.warning("Using pooler connection as is (works with IPv4)")
                    # We're not going to switch to direct connection anymore
                    # This avoids DNS resolution issues with IPv6-only hostnames

                # Проверяем, является ли это локальным хостом
                is_local = hostname in ("localhost", "127.0.0.1", "::1")
                logger.info(f"Database is {'local' if is_local else 'remote'}")

                # Если это не локальный хост, проверяем разрешение DNS
                if not is_local:
                    try:
                        ip_address = socket.gethostbyname(hostname)
                        logger.info(
                            f"DNS resolution successful for {hostname}: {ip_address}"
                        )
                    except socket.gaierror as e:
                        error_msg = f"DNS resolution failed for database hostname '{hostname}': {e}"
                        logger.exception(error_msg)

                        # Дополнительные диагностические сообщения
                        logger.exception("This could be due to:")
                        logger.exception("1. The hostname doesn't exist")
                        logger.exception("2. DNS service is not working")
                        logger.exception(
                            "3. VPN or network configuration is blocking DNS requests"
                        )
                        logger.exception(
                            "4. You need to use a local database instance instead"
                        )

                        # Проверяем локальный экземпляр Supabase
                        logger.info(
                            "Checking if local Supabase instance is available..."
                        )
                        try:
                            socket.create_connection(("127.0.0.1", 54322), timeout=3)
                            logger.info(
                                "Local Supabase instance appears to be available on 127.0.0.1:54322"
                            )
                            logger.info(
                                "Consider updating DATABASE__URL in .env to use the local instance"
                            )
                        except Exception as local_err:
                            logger.exception(
                                f"Local Supabase instance not available: {local_err}"
                            )

                        raise ConnectionError(error_msg)
            else:
                logger.warning("Could not extract hostname from database URL")
        except Exception as e:
            logger.warning(f"Error while trying to validate database hostname: {e}")

        # Safe URL for logging (hide password)
        db_url_safe = (
            db_url.split("@")[0].split(":")[0] + ":***@" + db_url.split("@")[1]
            if "@" in db_url
            else "invalid-format"
        )
        logger.info(f"Creating database engine with URL: {db_url_safe}")

        # ------------------------------------------------------------------
        # PgBouncer compatibility
        # ------------------------------------------------------------------
        # PgBouncer in *transaction* / *statement* mode cannot handle prepared
        # statement lifecycle across multiplexed sessions.  Even with
        # `statement_cache_size = 0` asyncpg will still generate *deterministic*
        # statement names ("__asyncpg_stmt_1__", "__asyncpg_stmt_2__", …).
        # When a physical Postgres connection is re-used by a new logical
        # session those names can collide, triggering
        # `DuplicatePreparedStatementError`.
        #
        # The canonical workaround is to (1) disable the cache and (2) make
        # statement names globally unique (e.g. via UUID).  We achieve that by
        # supplying a tiny `connection_class` that overrides
        # `Connection._get_unique_id()`.
        # ------------------------------------------------------------------

        from uuid import uuid4

        import asyncpg  # Local import to avoid mandatory dependency at import time

        class _UniqueStmtConnection(asyncpg.Connection):
            """asyncpg Connection with UUID-based prepared-statement IDs."""

            def _get_unique_id(self, prefix: str) -> str:
                # format:   __asyncpg_<prefix>_<uuid4>__
                return f"__asyncpg_{prefix}_{uuid4().hex}__"

        # ------------------------------------------------------------------
        # Isolation level
        # ------------------------------------------------------------------
        # PgBouncer in *transaction* mode already wraps every statement in a
        # server-side transaction boundary.  Attempting to emit an explicit
        # BEGIN via asyncpg (which SQLAlchemy does automatically when the
        # isolation level is anything other than AUTOCOMMIT) results in the
        # "cannot use Connection.transaction() in a manually started
        # transaction" InterfaceError.  To avoid this, we switch the driver
        # to AUTOCOMMIT when we detect that we are talking to a pooler.  For
        # regular direct connections we keep the default behaviour (i.e.
        # driver-managed implicit transactions).
        # Build connect_args dynamically so we can avoid named prepared
        # statements when talking to a transaction-mode pooler like PgBouncer.
        _connect_args = {
            # Disable statement cache size
            "statement_cache_size": 0,
            # Set timezone to UTC for consistent datetime handling
            "server_settings": {
                "timezone": "UTC",
                "application_name": "hireex",
            },
            # Remove prepare_threshold from _connect_args entirely.
            # Some older asyncpg versions do not accept prepare_threshold.
            "connection_class": _UniqueStmtConnection,
        }

        # Use a custom connection class with UUID-based names unconditionally.
        # Even with PgBouncer in *transaction* mode this is safe because we
        # also disable both statement caches below, meaning every query will
        # issue a fresh PREPARE/EXECUTE cycle and DEALLOCATE immediately
        # afterwards.  Unique names therefore prevent collisions *and* avoid
        # the "prepared statement does not exist" issue seen when the server
        # side statement is dealt with by PgBouncer between logical sessions.
        _connect_args["connection_class"] = _UniqueStmtConnection

        # Optimize server settings for concurrent access
        _connect_args["server_settings"] = {
            "statement_timeout": "120000",  # Increase to 120 seconds for heavy operations
            "idle_in_transaction_session_timeout": "30000",  # Kill idle transactions after 30s
            "application_name": "hireex",
            "jit": "off",  # Disable JIT for more predictable performance
            "tcp_keepalives_idle": "60",
            "tcp_keepalives_interval": "10",
            "tcp_keepalives_count": "6",
        }

        # CRITICAL: Always disable statement cache for asyncpg to avoid prepared statement issues with PgBouncer
        _connect_args["statement_cache_size"] = 0

        # Note: prepare_threshold is not supported in asyncpg, so we don't use it

        if is_pooler or is_local:
            logger.info(
                "Using NullPool for pooler/local connections to avoid loop shutdown issues"
            )
            pool_class = NullPool
            pool_kwargs = {}
        else:
            # MT-208: per-role sizing. Detect the workload via the
            # ``HIREEX_DB_ROLE`` env var so the same engine code handles
            # the FastAPI worker (default), the scoring flow, and the
            # in-process maintenance scheduler. Each role gets its own
            # pool ceiling so the API does not starve when scoring runs
            # 30 concurrent upserts; the previous code doubled the
            # configured pool_size for every direct connection
            # regardless of workload, which inflated the FastAPI worker
            # to 60 conns × N workers and saturated Supabase well
            # before scoring even started. Pool_timeout drops to 10 s
            # (configurable) so an exhausted pool fails fast instead of
            # stalling every caller for a full minute.
            role = (os.getenv("HIREEX_DB_ROLE") or "runtime").strip().lower()
            if role == "score":
                pool_size_v = int(settings.database.score_pool_size)
                overflow_v = int(settings.database.score_max_overflow)
            else:
                pool_size_v = int(settings.database.pool_size)
                overflow_v = int(settings.database.max_overflow)
            timeout_v = max(1, int(settings.database.pool_timeout_seconds))
            logger.info(
                "Using AsyncAdaptedQueuePool role=%s pool_size=%d max_overflow=%d "
                "pool_timeout=%ds",
                role,
                pool_size_v,
                overflow_v,
                timeout_v,
            )
            pool_class = AsyncAdaptedQueuePool
            pool_kwargs = {
                "pool_size": pool_size_v,
                "max_overflow": overflow_v,
                "pool_timeout": timeout_v,
                "pool_recycle": 1800,
                "pool_pre_ping": True,
                "echo_pool": settings.database.echo,
            }

        engine = create_async_engine(
            db_url,
            echo=settings.database.echo,
            isolation_level="AUTOCOMMIT" if is_pooler else "READ_COMMITTED",
            connect_args=_connect_args,
            poolclass=pool_class,
            **pool_kwargs,
        )
        # MT-580 instrumentation: tag whether the runtime engine boots in
        # AUTOCOMMIT mode (i.e. pooler in front). Lock-bearing call sites
        # inspect this and explicitly bracket their body in ``lock_scope``
        # so ``pg_advisory_xact_lock`` / ``SELECT FOR UPDATE`` survive.
        # Surfaced through ``get_pool_status`` so the dashboard can show
        # "advisory_lock_support=false (AUTOCOMMIT)" loud, not silent.
        try:
            engine.info["hireex_autocommit"] = bool(is_pooler)
            engine.info["hireex_is_pooler"] = bool(is_pooler)
        except Exception:
            pass

        # MT-513: install the ``DISCARD ALL`` checkin listener so any
        # connection that touched ``set_config('app.current_user_id', ...)``
        # gets wiped on pool return. The listener no-ops for connections
        # that never carried RLS state, so a 1-replica deploy pays one
        # round-trip per authenticated request and zero for unauth
        # traffic. When pgbouncer arrives this is the same hook the
        # operator's ``server_reset_query = DISCARD ALL`` config will
        # cover — keeping it engine-side is belt-and-braces independent
        # of pgbouncer.
        try:
            from core.db.rls import _install_discard_all_on_checkin

            _install_discard_all_on_checkin(engine.sync_engine)
        except Exception as exc:
            logger.warning(
                "rls.checkin_listener_install_failed err=%s — "
                "explicit clear_session_user remains the only defence",
                exc,
            )

        _engines[loop_id] = engine
        logger.info(
            "Database engine created with pool=%s autocommit=%s pooler=%s",
            pool_class.__name__,
            bool(is_pooler),
            bool(is_pooler),
        )
        if is_pooler:
            logger.warning(
                "MT-580: engine in AUTOCOMMIT (pooler detected). "
                "Lock-bearing call sites MUST wrap bodies in "
                "core.db.engine.lock_scope() to keep advisory locks "
                "and SELECT FOR UPDATE atomic.",
            )
            # MT-513: refuse a transaction-pool DSN until session-vars
            # are migrated to ``set_config(..., true)`` (transaction-
            # local). Today we only WARN — the operator may still run
            # session-pool mode safely. The runbook documents the
            # cutover. We do NOT auto-enable transaction-pool.
            logger.warning(
                "MT-513: pooler hostname detected. RLS session vars "
                "(``set_config(..., false)``) are session-scoped and "
                "WILL leak across multiplexed backends if pgbouncer is "
                "in transaction-pool mode. Keep ``pool_mode = session`` "
                "until MT-513 phase-2 lands. The MT-513 ``DISCARD ALL`` "
                "checkin listener is a partial mitigation but cannot "
                "cover the mid-request backend swap. See "
                "dev/runbooks/pgbouncer-cutover.md.",
            )

    return _engines[loop_id]


async def get_async_session_maker():
    """
    Create an async session factory from the engine.

    Returns:
        async_sessionmaker: Session factory for creating async sessions
    """
    engine = await get_engine()
    return async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
        autocommit=False,
    )


@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Get a SQLAlchemy async session with optimized settings for 2025.

    Features:
    - Configurable timeout based on operation type
    - Automatic retry logic for transient failures
    - Better error handling and connection cleanup

    Yields:
        AsyncSession: The SQLAlchemy async session

    Example:
        ```python
        async with get_session() as session:
            result = await session.execute(select(User))
        ```

    Session rollback guard: the teardown path used to call ``session.commit()``
    unconditionally, which raised :class:`PendingRollbackError` whenever
    the underlying asyncpg connection had been killed mid-yield (a 30-s
    ``idle_in_transaction_session_timeout`` plus a long-held supervisor
    lock is the canonical trigger). The new teardown inspects the
    session state and runs ``rollback()`` instead of ``commit()`` once
    the connection is no longer in a committable state, so the next
    pool checkout starts from a clean slate.
    """
    session_maker = await get_async_session_maker()

    # Retry logic for transient connection failures
    max_retries = 3
    retry_delay = 0.5

    for attempt in range(max_retries):
        try:
            async with session_maker() as session:
                try:
                    # Don't set a default timeout here - let operations set their own
                    yield session
                except Exception:
                    # Body raised: rollback before re-raise so the
                    # connection returns clean to the pool.
                    with suppress(Exception):
                        await session.rollback()
                    raise
                else:
                    # Body completed cleanly. Commit, but tolerate a
                    # poisoned session: if the underlying connection
                    # died while we yielded (idle-in-transaction
                    # timeout, pgbouncer reset, network blip), the
                    # session is in pending-rollback state and
                    # ``commit()`` will raise PendingRollbackError /
                    # InvalidRequestError. In that case fall back to
                    # ``rollback()`` so the next pool checkout starts
                    # from a clean state and the caller is not flooded
                    # with cosmetic teardown errors.
                    await _safe_commit_or_rollback(session)
                return
        except Exception as e:
            if attempt < max_retries - 1:
                # Check if it's a transient error. Include pool-exhaustion
                # signatures ("queuepool limit") so exhausted pools back off
                # and retry instead of surfacing an immediate 500.
                error_msg = str(e).lower()
                transient_markers = (
                    "connection",
                    "timeout",
                    "could not connect",
                    "queuepool limit",
                    "pool",
                )
                if any(msg in error_msg for msg in transient_markers):
                    logger.warning(
                        f"Transient DB error (attempt {attempt + 1}/{max_retries}): {e}",
                    )
                    await asyncio.sleep(
                        retry_delay * (2**attempt)
                    )  # Exponential backoff
                    continue
            logger.error(
                "DB session failed after %d attempt(s): %s",
                attempt + 1,
                e,
                exc_info=True,
            )
            raise


async def _safe_commit_or_rollback(session: AsyncSession) -> None:
    """Commit ``session``; rollback if the connection is poisoned.

    Session rollback guard: SQLAlchemy raises :class:`PendingRollbackError` (and
    sometimes :class:`InvalidRequestError`) when ``commit()`` runs on a
    session whose underlying DBAPI connection has been invalidated.
    The canonical trigger in hireex is the supervisor's
    ``_leader_lock`` holding an advisory lock for the duration of an
    ingest cycle; Postgres' ``idle_in_transaction_session_timeout``
    kills the backend after 30 s, and the next call on the session
    fails. The previous teardown mis-routed that into the retry loop
    and surfaced a noisy ``DB session failed`` ERROR every ~30 minutes
    (matching the supervisor cadence), poisoning the pool until
    MT-800 FIX B reset it.

    The fix: if ``session.in_transaction()`` is False, or if the
    session has dropped its bound connection, we bypass ``commit``
    entirely and emit a rollback (no-op when the txn is already gone)
    so the connection returns to the pool clean. If ``commit`` itself
    raises a known "transaction already invalid" signature we still
    attempt a final rollback and swallow the original exception — the
    session has nothing to commit, only state to clear.
    """
    # Fast path: session never entered a transaction (read-only or
    # autocommit). ``commit()`` is a no-op but does an extra round-trip;
    # ``rollback()`` is cheaper and identical in semantics here.
    try:
        in_txn = bool(session.in_transaction())
    except Exception:
        in_txn = False
    if not in_txn:
        with suppress(Exception):
            await session.rollback()
        return
    try:
        await session.commit()
    except Exception as exc:
        msg = str(exc).lower()
        # Match the SQLAlchemy 2.0 broken-transaction signatures we see
        # in prod logs (poisoned-connection teardown). Anything else is a
        # genuine commit failure and must surface — we still rollback
        # so the connection is left clean for the pool.
        broken_txn_markers = (
            "pendingrollbackerror",
            "can't reconnect",
            "invalid transaction",
            "rolled back",
            "this session's transaction has been rolled back",
        )
        with suppress(Exception):
            await session.rollback()
        if any(m in msg for m in broken_txn_markers):
            logger.warning(
                "get_session.commit_skipped_after_blip err=%s — "
                "session rolled back, connection returned to pool",
                type(exc).__name__,
            )
            return
        raise


async def create_db_and_tables() -> None:
    """Create all tables defined in SQLModel models."""
    engine = await get_engine()

    async with engine.begin() as conn:
        # Import all models here to ensure they're registered with SQLModel
        from core.db.models import JobListing  # noqa

        await conn.run_sync(SQLModel.metadata.create_all)


async def check_database_connection() -> tuple[bool, str | None]:
    """
    Check if the database connection works with proper timeout.

    Returns:
        Tuple of (is_connected, error_message)
    """
    try:
        engine = await get_engine()
        # Use asyncio.timeout for better control
        async with asyncio.timeout(10):  # 10 second timeout for connection check
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
                # Also check pool status
                pool_status = (
                    engine.pool.status() if hasattr(engine.pool, "status") else "N/A"
                )
                logger.info(
                    f"Database connection successful. Pool status: {pool_status}"
                )
        return True, None
    except TimeoutError:
        return False, "Database connection timeout (10s)"
    except ConnectionError as e:
        return False, str(e)
    except Exception as e:
        return False, f"Database connection error: {e}"


async def dump_job_payload(job_data: dict, prefix: str = "job"):
    """
    Dump job payload to file for debugging purposes.

    Args:
        job_data: Job data to dump
        prefix: Prefix for the filename
    """
    # Check if logging is disabled via environment variable
    if os.environ.get("DISABLE_JOB_LOGS", "").lower() == "true":
        logger.debug(f"Job payload logging disabled: {prefix} (DISABLE_JOB_LOGS=true)")
        return None

    try:
        # Create timestamped filename
        from datetime import datetime

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_dir = Path("logs")
        filename = log_dir / f"{prefix}_{timestamp}.json"

        # Sonar S7493: serialize first, then offload blocking filesystem
        # writes to a worker thread so the event loop is not stalled.
        # ``mkdir`` + ``write_text`` are cheap, but they are still sync
        # syscalls and this helper is fire-and-forget from request paths.
        payload = json.dumps(job_data, indent=2, default=str)

        def _write() -> None:
            log_dir.mkdir(exist_ok=True)
            filename.write_text(payload)

        await asyncio.to_thread(_write)

        logger.info(f"Job payload dumped to {filename}")
        return str(filename)
    except Exception as e:
        logger.exception(f"Error dumping job payload: {e}")
        return None


async def cleanup_engine() -> None:
    """
    Cleanup database engine and close all connections.
    Should be called when shutting down the application.
    """
    global _global_engine

    if _global_engine:
        await _global_engine.dispose()
        _global_engine = None
        logger.info("Database engine disposed successfully")


async def get_pool_status() -> dict[str, Any]:
    """
    Get current connection pool status for monitoring.

    Returns:
        Dictionary with pool statistics
    """
    engine = await get_engine()

    # MT-580: surface AUTOCOMMIT / pooler flags so MT-208's pool dashboard
    # turns advisory-lock support into a first-class boolean.
    autocommit = bool(engine.info.get("hireex_autocommit", False))
    is_pooler = bool(engine.info.get("hireex_is_pooler", False))

    if hasattr(engine.pool, "size"):
        return {
            "size": engine.pool.size(),
            "checked_in": engine.pool.checkedin(),
            "checked_out": engine.pool.checkedout(),
            "overflow": engine.pool.overflow(),
            "total": engine.pool.checkedout() + engine.pool.checkedin(),
            "autocommit": autocommit,
            "is_pooler": is_pooler,
            "advisory_lock_support": not autocommit,
        }
    return {
        "status": "Pool statistics not available (possibly using NullPool)",
        "autocommit": autocommit,
        "is_pooler": is_pooler,
        "advisory_lock_support": not autocommit,
    }


# ---------------------------------------------------------------------
# MT-24: maintenance engine (``app_admin`` role — BYPASSRLS).
# ---------------------------------------------------------------------
async def get_maintenance_engine() -> AsyncEngine:
    """Get a privileged engine connected as ``app_admin`` (BYPASSRLS).

    Used by Alembic, the in-process maintenance scheduler (MT-13),
    and any cron / cleanup job that needs to walk every user's data
    without setting RLS session vars per row.

    Returns:
        AsyncEngine: Cached per running event loop, mirroring
        :func:`get_engine`.
    """
    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    async with _maintenance_engine_lock:
        if loop_id in _maintenance_engines:
            return _maintenance_engines[loop_id]
        settings = get_settings_for_user(_default_user_id())
        db_url = settings.database.resolved_maintenance_url()
        if not db_url.startswith(_ASYNCPG_URL_PREFIX):
            db_url = db_url.replace(
                "postgresql://",
                _ASYNCPG_URL_PREFIX,
            )
        # Reuse the same conservative connect_args / pool tactics as the
        # runtime engine. The maintenance scheduler is low-volume; a
        # NullPool keeps connection lifetime predictable across loops.
        from uuid import uuid4

        import asyncpg

        class _UniqueStmtConnection(asyncpg.Connection):
            """asyncpg Connection with UUID-based prepared-statement IDs."""

            def _get_unique_id(self, prefix: str) -> str:
                return f"__asyncpg_{prefix}_{uuid4().hex}__"

        connect_args: dict[str, Any] = {
            "statement_cache_size": 0,
            "connection_class": _UniqueStmtConnection,
            "server_settings": {
                "timezone": "UTC",
                "application_name": "hireex_maintenance",
            },
        }
        engine = create_async_engine(
            db_url,
            echo=settings.database.echo,
            isolation_level="READ_COMMITTED",
            connect_args=connect_args,
            poolclass=NullPool,
        )
        # MT-151 boot-time guard: refuse to register the engine when the
        # connecting role is the RLS-gated runtime user. Silent fallback
        # to runtime DSN (resolved_maintenance_url returns self.url when
        # maintenance_url is unset) was the root cause of every cron job
        # seeing zero rows in prod.
        try:
            async with engine.connect() as probe:
                role = (await probe.execute(text("SELECT current_user"))).scalar()
        except Exception:
            await engine.dispose()
            raise
        if role == "app_user_login":
            await engine.dispose()
            raise RuntimeError(
                "maintenance engine connected as runtime role "
                "'app_user_login'; configure "
                "HIREEX_DATABASE__MAINTENANCE_URL to a BYPASSRLS role "
                "(supabase_admin or app_admin) — see MT-151",
            )
        _maintenance_engines[loop_id] = engine
        logger.info(
            "maintenance.engine.role=%s (BYPASSRLS expected)",
            role,
        )
    return _maintenance_engines[loop_id]


@asynccontextmanager
async def get_maintenance_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield a privileged ``AsyncSession`` (BYPASSRLS).

    Mirrors :func:`get_session` but talks to the ``app_admin``
    Postgres role. Used by the maintenance scheduler (MT-13) so
    retention sweeps see every user's rows.

    Yields:
        AsyncSession bound to the maintenance engine.
    """
    engine = await get_maintenance_engine()
    session_maker = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
        autocommit=False,
    )
    async with session_maker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
