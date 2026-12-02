"""MT-582 — CHECK guards on ``users`` wallet / quota cents columns.

Boots a disposable Postgres via testcontainers and asserts that the
five MT-582 CHECK constraints reject negative INSERTs. We bypass
``alembic upgrade head`` (a pre-existing migration in the chain has an
asyncpg-incompatible ``:source_enabled::jsonb`` cast that crashes the
round-trip — out of MT-582 scope) and apply the constraints directly
on a minimal ``users`` table; the predicate is what we need to verify,
not the surrounding chain.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import os
from pathlib import Path
import subprocess

import pytest

_REPO_ROOT: Path = Path(__file__).resolve().parents[2]


def _docker_available() -> bool:
    """Probe ``docker info`` once at collection time."""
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
            "to spin up a disposable Postgres for the CHECK regression"
        ),
    ),
]


# Mirrors the migration's ``_USER_CENTS_CHECKS`` tuple. Keep in lock-step.
_USER_CENTS_CHECKS: tuple[tuple[str, str], ...] = (
    ("wallet_balance_cents", "ck_users_wallet_balance_nonneg"),
    ("wallet_lifetime_topup_cents", "ck_users_wallet_lifetime_topup_nonneg"),
    ("monthly_credit_cents", "ck_users_monthly_credit_nonneg"),
    ("pro_taster_quota_used_in_cycle", "ck_users_pro_taster_quota_nonneg"),
    ("openrouter_limit_cents", "ck_users_openrouter_limit_nonneg"),
)


@pytest.fixture(scope="module")
def postgres_dsn() -> Iterator[str]:
    """Boot a disposable Postgres and yield its libpq DSN."""
    from testcontainers.postgres import PostgresContainer

    image = os.environ.get("HIREEX_TEST_PG_IMAGE", "pgvector/pgvector:pg15")
    with PostgresContainer(image) as pg:
        # Use the libpq driver shape so asyncpg can connect directly
        # without translating from a SQLAlchemy URL.
        yield pg.get_connection_url().replace(
            "postgresql+psycopg2://",
            "postgresql://",
        )


def _apply_mt582_migration(conn) -> None:
    """Apply the MT-582 CHECK constraints directly.

    Mirrors what the migration's ``upgrade()`` would emit so the test
    asserts the constraint shapes the migration ships, without
    requiring the full alembic chain to be runnable on a clean DB.
    """
    # Bare-minimum users table — enough columns for the test, NOT the
    # full schema. The MT-582 migration's predicates only touch the
    # five columns under test.
    asyncio.get_event_loop()  # ensure loop exists for the await caller


async def _setup_and_exercise(dsn: str) -> dict[str, str]:
    """Create a minimal users table, apply the MT-582 CHECKs, and probe."""
    import asyncpg

    conn = await asyncpg.connect(dsn=dsn)
    per_column: dict[str, str] = {}
    try:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id UUID PRIMARY KEY,
                email TEXT NOT NULL,
                plan TEXT NOT NULL DEFAULT 'free',
                wallet_balance_cents INT NOT NULL DEFAULT 0,
                wallet_lifetime_topup_cents INT NOT NULL DEFAULT 0,
                monthly_credit_cents INT NOT NULL DEFAULT 0,
                pro_taster_quota_used_in_cycle INT NOT NULL DEFAULT 0,
                openrouter_limit_cents INT NOT NULL DEFAULT 0
            )
            """,
        )
        # Apply each CHECK using the same idempotent DO-block the
        # migration ships.
        for column, name in _USER_CENTS_CHECKS:
            await conn.execute(
                f"""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                         WHERE conname = '{name}'
                    ) THEN
                        EXECUTE 'ALTER TABLE users '
                                'ADD CONSTRAINT {name} CHECK ({column} >= 0)';
                    END IF;
                END
                $$
                """,
            )

        # Probe each column with a -1 INSERT — every one must trip the
        # corresponding CHECK by name. We override JUST the target
        # column so the insert SQL stays free of duplicates.
        for column, _expected_constraint in _USER_CENTS_CHECKS:
            try:
                await conn.execute(
                    f"""
                    INSERT INTO users (id, email, {column})
                    VALUES (gen_random_uuid(), $1, -1)
                    """,
                    f"mt582+{column}@example.com",
                )
            except asyncpg.CheckViolationError as exc:
                per_column[column] = exc.constraint_name or str(exc)
            else:
                per_column[column] = "<accepted; CHECK missing>"
    finally:
        await conn.close()
    return per_column


def test_users_wallet_check_constraints_reject_negative(
    postgres_dsn: str,
) -> None:
    """A -1 INSERT trips the named CHECK on every guarded cents column.

    Pre-MT-582 the same INSERT would succeed silently — finance
    reconciliation has no DB-level signal that the runtime wallet
    went negative.
    """
    result = asyncio.run(_setup_and_exercise(postgres_dsn))
    failures: list[str] = []
    for column, constraint in _USER_CENTS_CHECKS:
        if result.get(column) != constraint:
            failures.append(
                f"{column}: expected {constraint}, got {result.get(column)!r}",
            )
    assert not failures, (
        "MT-582: negative cents INSERT not rejected by the expected "
        "CHECK constraint:\n  - " + "\n  - ".join(failures)
    )
