"""Latency benchmark for ``GET /stats/aggregate`` (T-504).

Builds a disposable Postgres schema in a temporary database, seeds
10 k synthetic ``job_listings`` rows with realistic timestamps + scores,
measures per-window latency for the ``/stats/aggregate`` endpoint.

Usage (uses ``HIREEX_BENCH_DB_URL`` to point at an already-running
Postgres, or falls back to the docker compose DSN used by dev):

    uv run --python 3.12 python scripts/bench_stats_aggregate.py

The ticket target is < 300 ms per window on a 10 k-row DB. This script
prints the measured p50 / p95 (ten runs each) and a PASS / FAIL banner
so CI + humans can tell at a glance.

Run it against an isolated ``_bench`` database — the safety rail below
aborts on any DSN whose database name lacks a ``_bench`` / ``_test`` /
``_e2e`` suffix so the script can never race against live data.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import random
import statistics
import sys
import time
from uuid import uuid4

import asyncpg
import httpx
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

_ROW_COUNT: int = 10_000
_WINDOWS: tuple[str, ...] = ("today", "7d", "30d", "lifetime")
_RUNS: int = 10
_LATENCY_TARGET_MS: float = 300.0


def _resolve_dsn() -> str:
    """Return a bench DSN, defaulting to the docker compose dev container.

    Honours ``HIREEX_BENCH_DB_URL`` (typed via ``Settings.bench.db_url``)
    when set, otherwise rewrites the dev DSN to use a ``_bench`` suffix.
    The returned DSN always targets an ``asyncpg`` driver.
    """
    from core.config import BenchSettings

    env = BenchSettings().db_url
    if env:
        return env
    # Default to the dev compose Postgres on 127.0.0.1:15432 (see
    # docker-compose.yml). The database is created by this script.
    return "postgresql+asyncpg://hireex:hireex@127.0.0.1:15432/hireex_bench"


def _assert_safe(dsn: str) -> None:
    """Refuse to run against a DSN whose database name is not clearly disposable."""
    lowered = dsn.lower()
    if not any(token in lowered for token in ("_bench", "_test", "_e2e")):
        raise SystemExit(
            f"Refusing to run bench against DSN {dsn!r} — the database name "
            "must include _bench / _test / _e2e so a mistaken DSN can't "
            "touch live data.",
        )


async def _ensure_database(dsn: str) -> None:
    """CREATE DATABASE if missing, then CREATE EXTENSION pgcrypto etc."""
    # Extract db name, then connect to postgres admin DB to CREATE it.
    # asyncpg's DSN parsing handles the 'postgresql+asyncpg://' prefix.
    raw_dsn = dsn.replace("postgresql+asyncpg://", "postgresql://")
    # rough split: everything before last '/' is the host block; after is db.
    host_block, _, db_name = raw_dsn.rpartition("/")
    admin_dsn = f"{host_block}/postgres"
    conn = await asyncpg.connect(dsn=admin_dsn)
    try:
        exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1",
            db_name,
        )
        if not exists:
            # CREATE DATABASE can't run in a transaction block; asyncpg's
            # implicit commit lets the statement stand on its own here.
            await conn.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await conn.close()


async def _bootstrap_schema(engine: object) -> None:
    """Create the minimal ``job_listings`` schema the stats route needs.

    Not the full SQLModel schema — just the columns the aggregate
    queries touch. Kept in sync by fingerprint: any new column the route
    references must be added here.
    """
    from sqlalchemy import text

    statements = (
        "DROP TABLE IF EXISTS job_listings CASCADE",
        """
        CREATE TABLE job_listings (
            id SERIAL PRIMARY KEY,
            source TEXT NOT NULL DEFAULT 'bench',
            external_id TEXT NOT NULL,
            role_title TEXT NOT NULL,
            company_title TEXT NOT NULL,
            role_location TEXT,
            role_description TEXT NOT NULL DEFAULT '',
            work_type TEXT,
            job_posting_url TEXT NOT NULL DEFAULT 'https://bench',
            posting_date TIMESTAMPTZ,
            collection_date TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            first_seen TIMESTAMPTZ,
            last_seen TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            unified_score DOUBLE PRECISION,
            match_score DOUBLE PRECISION,
            role_fit DOUBLE PRECISION,
            stack_match DOUBLE PRECISION,
            ai_depth DOUBLE PRECISION,
            salary_potential DOUBLE PRECISION,
            growth DOUBLE PRECISION,
            user_action TEXT,
            user_action_ts TIMESTAMPTZ,
            is_archived BOOLEAN NOT NULL DEFAULT FALSE,
            duplicate_of INTEGER
        )
        """,
        "CREATE INDEX job_listings_updated_at_idx ON job_listings (updated_at)",
        (
            "CREATE INDEX job_listings_first_seen_idx "
            "ON job_listings (COALESCE(first_seen, collection_date))"
        ),
        (
            "CREATE INDEX job_listings_user_action_idx "
            "ON job_listings (user_action) "
            "WHERE user_action IS NOT NULL"
        ),
    )
    async with engine.begin() as conn:  # type: ignore[attr-defined]
        for stmt in statements:
            await conn.execute(text(stmt))


async def _seed_rows(session: AsyncSession, *, n: int) -> None:
    """Insert ``n`` synthetic rows using a single COPY-style bulk INSERT.

    Rows span the last 60 days on ``first_seen`` / ``updated_at`` so the
    per-window queries each see a meaningful slice.
    """
    from sqlalchemy import text

    now = datetime.now(tz=UTC)
    actions = ("applied", "skipped", "next", None, None, None)
    batch: list[dict[str, object]] = []
    for i in range(n):
        days_back = random.randint(0, 60)
        ts = now - timedelta(
            days=days_back,
            hours=random.randint(0, 23),
            minutes=random.randint(0, 59),
        )
        action = random.choice(actions)
        score = random.uniform(0, 100) if random.random() > 0.05 else None
        batch.append(
            {
                "external_id": f"bench-{uuid4().hex[:12]}-{i}",
                "role_title": f"Role {i}",
                "company_title": f"Company {i % 200}",
                "role_location": "Remote",
                "work_type": random.choice(
                    ("remote", "hybrid", "onsite", "unknown"),
                ),
                "posting_date": ts,
                "first_seen": ts,
                "collection_date": ts,
                "updated_at": ts,
                "unified_score": score,
                "match_score": score,
                "role_fit": (
                    round(random.uniform(0, 10), 1) if score is not None else None
                ),
                "stack_match": (
                    round(random.uniform(0, 10), 1) if score is not None else None
                ),
                "ai_depth": (
                    round(random.uniform(0, 10), 1) if score is not None else None
                ),
                "salary_potential": (
                    round(random.uniform(0, 10), 1) if score is not None else None
                ),
                "growth": (
                    round(random.uniform(0, 10), 1) if score is not None else None
                ),
                "user_action": action,
                "user_action_ts": ts if action else None,
                "is_archived": False,
                "duplicate_of": None,
            },
        )
    # Chunk into batches of 500 so SQLAlchemy's per-execution bind-param
    # list stays well below Postgres' 65 k parameter ceiling.
    insert_sql = text(
        """
        INSERT INTO job_listings (
            external_id, role_title, company_title, role_location,
            work_type, posting_date, first_seen, collection_date,
            updated_at, unified_score, match_score, role_fit,
            stack_match, ai_depth, salary_potential, growth,
            user_action, user_action_ts, is_archived, duplicate_of
        ) VALUES (
            :external_id, :role_title, :company_title, :role_location,
            :work_type, :posting_date, :first_seen, :collection_date,
            :updated_at, :unified_score, :match_score, :role_fit,
            :stack_match, :ai_depth, :salary_potential, :growth,
            :user_action, :user_action_ts, :is_archived, :duplicate_of
        )
        """,
    )
    chunk_size = 500
    for start in range(0, len(batch), chunk_size):
        chunk = batch[start : start + chunk_size]
        await session.execute(insert_sql, chunk)
    await session.commit()


async def _measure(
    dsn: str,
    session: AsyncSession,
) -> dict[str, dict[str, float]]:
    """Measure per-window p50/p95 latency by calling the aggregate route.

    Uses FastAPI's test client so the measurement includes FastAPI's
    middleware + serialisation, not just the raw SQL — that's what the
    user sees.
    """
    _ = dsn
    from api.dependencies import get_db
    from api.main import app
    from api.routes.stats import _STATS_AGG_CACHE

    async def _gen():  # type: ignore[no-untyped-def]
        yield session

    app.dependency_overrides[get_db] = _gen
    out: dict[str, dict[str, float]] = {}
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://bench",
        ) as client:
            for window in _WINDOWS:
                samples_ms: list[float] = []
                for _ in range(_RUNS):
                    _STATS_AGG_CACHE.clear()  # bypass the 60s cache
                    t0 = time.perf_counter()
                    resp = await client.get(
                        f"/stats/aggregate?window={window}",
                    )
                    t1 = time.perf_counter()
                    if resp.status_code != 200:
                        raise SystemExit(
                            f"bench failed for window={window}: "
                            f"{resp.status_code} {resp.text}",
                        )
                    samples_ms.append((t1 - t0) * 1000.0)
                samples_ms.sort()
                out[window] = {
                    "min_ms": samples_ms[0],
                    "p50_ms": statistics.median(samples_ms),
                    "p95_ms": samples_ms[max(0, int(len(samples_ms) * 0.95) - 1)],
                    "max_ms": samples_ms[-1],
                }
    finally:
        app.dependency_overrides.pop(get_db, None)
    return out


async def _main() -> int:
    random.seed(42)  # deterministic fixtures
    dsn = _resolve_dsn()
    _assert_safe(dsn)
    print(f"[bench] dsn = {dsn}")
    await _ensure_database(dsn)
    engine = create_async_engine(dsn, pool_pre_ping=True, future=True)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    await _bootstrap_schema(engine)
    async with sessionmaker() as session:
        print(f"[bench] seeding {_ROW_COUNT} rows...")
        t0 = time.perf_counter()
        await _seed_rows(session, n=_ROW_COUNT)
        print(f"[bench] seed took {(time.perf_counter() - t0):.2f}s")
    async with sessionmaker() as session:
        print("[bench] measuring /stats/aggregate latency...")
        latencies = await _measure(dsn, session)
    print(f"{'window':<10} {'min ms':>8} {'p50 ms':>8} {'p95 ms':>8} {'max ms':>8}")
    worst = 0.0
    for w in _WINDOWS:
        row = latencies[w]
        print(
            f"{w:<10} "
            f"{row['min_ms']:>8.1f} {row['p50_ms']:>8.1f} "
            f"{row['p95_ms']:>8.1f} {row['max_ms']:>8.1f}",
        )
        worst = max(worst, row["p95_ms"])
    print()
    if worst > _LATENCY_TARGET_MS:
        print(
            f"FAIL: worst p95 {worst:.1f} ms > target {_LATENCY_TARGET_MS:.0f} ms",
        )
        return 1
    print(
        f"PASS: worst p95 {worst:.1f} ms <= target {_LATENCY_TARGET_MS:.0f} ms",
    )
    return 0


if __name__ == "__main__":
    # Silence the mypy noise about unused imports.
    _ = Decimal
    sys.exit(asyncio.run(_main()))
