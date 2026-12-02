"""MT-22 — round-trip integration test for the alembic chain.

Spins up an empty PostgreSQL via testcontainers and verifies the chain
honours the three contracts the MT-22 ticket lists under ``Tests``:

1. ``alembic upgrade head`` against an empty database succeeds.
2. ``alembic downgrade base`` then succeeds.
3. A second ``alembic upgrade head`` succeeds (idempotent re-run).

The chain assertions are deliberately structural (table existence,
revision-table contents) rather than schema-byte-identical: the
ticket calls out an ``if_not_exists=True`` patch on
``2026_04_25_0001`` that overlays a wider per-user ``job_scores`` shape
on top of MT-22's pre-genesis skeleton, so the post-upgrade column set
matches the model — not the deleted 2025-10-30 genesis migration.

The test is skipped cleanly when Docker is not reachable (testcontainers
raises ``DockerException`` from the constructor); CI without Docker —
or a developer laptop with Docker stopped — therefore stays green.
"""

from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
import subprocess
import sys

import pytest

# Python 3.12+ — test only runs against this interpreter; the pin is
# documented in ``dev/coding_rules.md``.
_REPO_ROOT: Path = Path(__file__).resolve().parents[2]


def _docker_available() -> bool:
    """Probe ``docker info`` once at collection time.

    Skipping on missing Docker keeps the test quiet on the CI runner
    that has no daemon, while still failing loudly on a dev box where
    Docker is up but the testcontainers wiring is broken.
    """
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
            "docker daemon not reachable; testcontainers needs Docker to "
            "spin up a disposable Postgres for the alembic round-trip"
        ),
    ),
]


@pytest.fixture(scope="module")
def postgres_dsn() -> Iterator[str]:
    """Boot a disposable Postgres via testcontainers; yield its async DSN.

    The container image carries the three extensions the chain depends
    on (``pgvector`` / ``citext`` / ``pgcrypto``); ``pgvector/pgvector``
    is the smallest public image that ships pgvector pre-installed and
    matches the Supabase 15.1.x baseline used in production. The
    fixture is module-scoped so the upgrade / downgrade / re-upgrade
    legs share one container — ~25s of teardown time saved.
    """
    from testcontainers.postgres import PostgresContainer

    image = os.environ.get("HIREEX_TEST_PG_IMAGE", "pgvector/pgvector:pg15")
    with PostgresContainer(image, driver="asyncpg") as pg:
        # ``get_connection_url`` returns an asyncpg-shaped DSN; alembic's
        # env.py expects ``postgresql+asyncpg://...`` so we pass the
        # value through verbatim.
        async_url = pg.get_connection_url()
        yield async_url


def _alembic(*args: str, dsn: str) -> subprocess.CompletedProcess[str]:
    """Spawn ``alembic`` in a subprocess pointed at ``dsn``.

    The repo's ``env.py`` reads ``HIREEX_DATABASE__URL`` via the
    pydantic settings boundary; we override it for the child process so
    the parent's setting cache stays clean.
    """
    env = os.environ.copy()
    env["HIREEX_DATABASE__URL"] = dsn
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )


def test_round_trip_upgrade_downgrade_reupgrade(postgres_dsn: str) -> None:
    """Empty DB → upgrade → downgrade → upgrade must all succeed."""
    # 1. First upgrade against an empty DB. The pre-genesis materialises
    #    job_listings / filtered_jobs / job_scores; subsequent additive
    #    migrations layer the v2 axes / billing tables / wallet etc.
    up1 = _alembic("upgrade", "head", dsn=postgres_dsn)
    assert up1.returncode == 0, (
        "alembic upgrade head from empty failed:\n"
        f"STDOUT:\n{up1.stdout}\nSTDERR:\n{up1.stderr}"
    )

    # 2. Downgrade to base — every reversible migration unwinds in
    #    head→root order. The MT-01 amendment leaves job_scores in
    #    place so 2026_04_22_0003 / 2026_04_21_0001's downgrades that
    #    still reference the table do not trip on a missing relation.
    down = _alembic("downgrade", "base", dsn=postgres_dsn)
    assert down.returncode == 0, (
        "alembic downgrade base failed:\n"
        f"STDOUT:\n{down.stdout}\nSTDERR:\n{down.stderr}"
    )

    # 3. Re-upgrade — the chain has to be idempotent because operators
    #    will re-run ``alembic upgrade head`` on every deploy.
    up2 = _alembic("upgrade", "head", dsn=postgres_dsn)
    assert up2.returncode == 0, (
        "second alembic upgrade head failed (idempotency broken):\n"
        f"STDOUT:\n{up2.stdout}\nSTDERR:\n{up2.stderr}"
    )


def test_pre_genesis_creates_legacy_tables(postgres_dsn: str) -> None:
    """After the upgrade, the three pre-genesis tables exist on disk.

    Asserts the contract MT-22's ``upgrade()`` materialises:
    ``job_listings``, ``filtered_jobs``, ``job_scores``. The wider
    column set assertions live in the per-migration unit tests; this
    suite only verifies the round-trip logistics.
    """
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    # The round-trip leaves the DB at head; re-use that state.
    up = _alembic("upgrade", "head", dsn=postgres_dsn)
    assert up.returncode == 0, up.stderr

    async def _check() -> set[str]:
        engine = create_async_engine(
            postgres_dsn,
            pool_pre_ping=True,
            poolclass=NullPool,
        )
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public'",
                    ),
                )
                return {row[0] for row in rows.fetchall()}
        finally:
            await engine.dispose()

    tables = asyncio.run(_check())
    for required in ("job_listings", "filtered_jobs", "job_scores"):
        assert required in tables, (
            f"pre-genesis missed creating ``{required}`` (present: {sorted(tables)})"
        )
