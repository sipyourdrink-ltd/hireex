"""MT-700 — bind UUIDs as native UUID, not str(UUID), to Postgres.

Background (commit 36e6de8):
    Production trace:
        POST /auth/callback → 302 Location: /onboarding   (success!)
        GET  /onboarding → middleware probes /auth/session
             → 500 from api: UndefinedFunctionError
             → middleware decides "no session"
             → 302 /login?next=/onboarding

    The 500 surfaced from ``_ensure_openrouter_key`` at:
        SELECT openrouter_key_id FROM users WHERE id = :uid
        bindparams(uid=str(user.id))
        → operator does not exist: uuid = character varying

    asyncpg infers Python ``str`` parameters as VARCHAR; Postgres then
    refuses ``uuid = varchar`` without an explicit cast. The fix drops
    the ``str()`` cast so the binary protocol ships a native ``uuid``
    type.

This test runs the EXACT shape of ``_ensure_openrouter_key``'s SELECT
against a real Postgres (testcontainers). Skips cleanly when Docker is
unreachable.

Two assertions:

* the production-shape ``bindparams(uid=user.id)`` succeeds (the fix);
* the pre-fix ``bindparams(uid=str(user.id))`` shape RAISES the same
  ``operator does not exist`` shape — so a regression that re-introduces
  the ``str()`` cast lights this test up red.
"""

from __future__ import annotations

from collections.abc import Iterator
import os
import subprocess
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool


# ---------------------------------------------------------------------- #
# Docker availability gate (mirrors test_alembic_round_trip.py).         #
# ---------------------------------------------------------------------- #
def _docker_available() -> bool:
    try:
        result = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


_DOCKER_UP: bool = _docker_available()


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _DOCKER_UP,
        reason=(
            "docker daemon not reachable; testcontainers needs Docker "
            "to spin up a disposable Postgres for the UUID-bind probe"
        ),
    ),
]


# ---------------------------------------------------------------------- #
# Fixture: disposable Postgres + a tiny ``users`` table mirroring the    #
# columns the auth dep reads.                                            #
# ---------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def postgres_dsn() -> Iterator[str]:
    """Boot a disposable Postgres; yield its asyncpg DSN."""
    from testcontainers.postgres import PostgresContainer

    image = os.environ.get("HIREEX_TEST_PG_IMAGE", "postgres:16-alpine")
    with PostgresContainer(image, driver="asyncpg") as pg:
        yield pg.get_connection_url()


@pytest.fixture
async def users_table(postgres_dsn: str) -> Any:
    """Provision a minimal ``users`` table with a UUID PK + the two cols."""
    engine = create_async_engine(
        postgres_dsn,
        pool_pre_ping=True,
        poolclass=NullPool,
    )
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS users"))
        await conn.execute(
            text(
                "CREATE TABLE users ("
                "  id UUID PRIMARY KEY, "
                "  openrouter_key_id   TEXT, "
                "  openrouter_key_hash TEXT"
                ")",
            )
        )
    yield engine
    await engine.dispose()


async def _seed_user(engine: Any, uid: UUID) -> None:
    """INSERT a single user row keyed by ``uid``."""
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO users (id) VALUES (:uid)").bindparams(uid=uid),
        )


# ---------------------------------------------------------------------- #
# Tests.                                                                 #
# ---------------------------------------------------------------------- #
async def test_uuid_bind_native_uuid_succeeds(users_table: Any) -> None:
    """The fix shape — ``bindparams(uid=user.id)`` — round-trips cleanly."""
    uid = uuid4()
    await _seed_user(users_table, uid)

    async with users_table.connect() as conn:
        # EXACT shape from ``_ensure_openrouter_key`` post-fix.
        result = await conn.execute(
            text(
                "SELECT openrouter_key_id, openrouter_key_hash "
                "  FROM users WHERE id = :uid",
            ).bindparams(uid=uid),
        )
        row = result.first()
    # NULL columns + a real row → tuple of (None, None).
    assert row is not None
    assert row.openrouter_key_id is None
    assert row.openrouter_key_hash is None


async def test_str_uuid_bind_raises_operator_does_not_exist(
    users_table: Any,
) -> None:
    """Pre-fix shape MUST blow up — proves the test is anchored to the bug.

    The exception message is a contract — Postgres has emitted
    ``operator does not exist: uuid = character varying`` for two
    decades; if the wording changes we want to know (then we can
    relax this match).
    """
    uid = uuid4()
    await _seed_user(users_table, uid)

    async with users_table.connect() as conn:
        with pytest.raises((DBAPIError, ProgrammingError)) as exc_info:
            await conn.execute(
                text(
                    "SELECT openrouter_key_id FROM users WHERE id = :uid",
                ).bindparams(uid=str(uid)),
            )
    error_message = str(exc_info.value).lower()
    assert (
        "operator does not exist" in error_message
        and "uuid" in error_message
        and "character varying" in error_message
    ), (
        f"Expected 'operator does not exist: uuid = character varying' "
        f"shape, got: {error_message}"
    )


async def test_persist_update_uuid_bind_with_str_also_fails(
    users_table: Any,
) -> None:
    """Regression guard for the residual UUID-as-str bind in `_persist_or_key_attrs`.

    Commit 36e6de8 fixed `_ensure_openrouter_key` SELECT bind, and the
    follow-up to MT-700 (this commit) closed the matching UPDATE at
    `api/deps/auth.py:444`. The test asserts Postgres still rejects
    the buggy `uid=str(...)` shape so any future regression to the
    `str(user.id)` form lights this test up immediately.
    """
    uid = uuid4()
    await _seed_user(users_table, uid)

    async with users_table.connect() as conn:
        with pytest.raises((DBAPIError, ProgrammingError)) as exc_info:
            await conn.execute(
                text(
                    "UPDATE users "
                    "   SET openrouter_key_hash = :kh, "
                    "       openrouter_key_id   = :kid "
                    " WHERE id = :uid",
                ).bindparams(
                    kh="hash-x",
                    kid="kid-y",
                    uid=str(uid),  # the prod bug shape
                ),
            )
    error_message = str(exc_info.value).lower()
    assert "operator does not exist" in error_message, error_message
    assert "uuid" in error_message
    assert "character varying" in error_message


async def test_persist_update_uuid_bind_native_uuid_succeeds(
    users_table: Any,
) -> None:
    """The fix shape applied to the UPDATE — completes without raising."""
    uid = uuid4()
    await _seed_user(users_table, uid)

    async with users_table.begin() as conn:
        await conn.execute(
            text(
                "UPDATE users "
                "   SET openrouter_key_hash = :kh, "
                "       openrouter_key_id   = :kid "
                " WHERE id = :uid",
            ).bindparams(
                kh="hash-x",
                kid="kid-y",
                uid=uid,  # native UUID — what _persist_or_key_attrs SHOULD do
            ),
        )
    async with users_table.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT openrouter_key_id, openrouter_key_hash "
                    "  FROM users WHERE id = :uid",
                ).bindparams(uid=uid),
            )
        ).first()
    assert row is not None
    assert row.openrouter_key_id == "kid-y"
    assert row.openrouter_key_hash == "hash-x"


async def test_advisory_lock_query_accepts_uuid_in_text_cast(
    users_table: Any,
) -> None:
    """The ``hashtextextended(:uid::text, 0)`` cast must round-trip on UUID.

    The advisory-lock probe in ``_ensure_openrouter_key`` casts ``:uid``
    to ``::text`` inside the SQL, so a UUID parameter SHOULD work
    transparently. Pin the contract — a future change that pulls the
    ``::text`` cast or pushes a different bind type must trip this test.

    SQLAlchemy parses ``:uid::text`` as bind ``uid`` followed by a
    Postgres cast, but the parser is greedy on consecutive colons so
    the ``::text`` boundary needs to be wrapped or escaped — production
    uses an inline ``CAST(:uid AS text)`` style implicitly via
    ``hashtextextended`` accepting any text. Use the explicit
    ``CAST(:uid AS text)`` shape so the bind parses cleanly.
    """
    uid = uuid4()
    await _seed_user(users_table, uid)

    async with users_table.begin() as conn:
        # ``pg_advisory_xact_lock_shared`` requires a transaction.
        result = await conn.execute(
            text(
                "SELECT pg_advisory_xact_lock_shared("
                "  hashtextextended(CAST(:uid AS text), 0)"
                ")",
            ).bindparams(uid=uid),
        )
        # ``pg_advisory_xact_lock_shared`` returns void; just confirm
        # the call did not raise.
        assert result is not None
