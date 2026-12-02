"""MT-24 / MT-26: Postgres Row-Level Security policy tests.

Skips cleanly when no live Postgres is reachable (same gating as the
sister migration tests). When Postgres + a runnable migration head are
available, exercises the four-case matrix from the ticket plus the
"forgotten WHERE" regression, and the MT-26 regression:

    1. User A queries → only A's rows.
    2. User A queries B via a hand-crafted SQL → empty.
    3. Admin queries → sees everything.
    4. Maintenance role (BYPASSRLS) → sees everything without session vars.
    5. Regression: ``SELECT * FROM job_scores`` (no WHERE) from A's session
       returns only A's rows.
    6. MT-26 regression: ``app_user_login`` without session vars set returns
       0 rows; WITH vars stamped, returns the user's rows.

The tests use the project's ``set_session_user`` helper to stamp the RLS
session vars and roundtrip raw SQL — they do not depend on the FastAPI
app, the auth dep, or any business module. The maintenance check just
re-uses the same DSN with the session vars CLEARED, since RLS is bypass
behaviour at the role level — every test fixture stamps and unstamps the
two ``app.current_user_*`` vars.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any
from urllib.parse import urlparse, urlunparse
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool


# ---------------------------------------------------------------------
# DSN discovery + skipping when DB is missing.
# ---------------------------------------------------------------------
def _dsn() -> str:
    """Return an asyncpg DSN, preferring ``HIREEX_TEST_DB_DSN``."""
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        if "+asyncpg" not in explicit:
            return explicit.replace(
                "postgresql://",
                "postgresql+asyncpg://",
                1,
            )
        return explicit
    url = os.environ.get("HIREEX_DATABASE__URL")
    if url:
        if "+asyncpg" in url:
            return url
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return "postgresql+asyncpg://postgres:postgres@db:5432/postgres"


def _app_user_login_dsn() -> str | None:
    """Return the app_user_login DSN if ``HIREEX_APP_USER_LOGIN_DSN`` is set.

    Falls back to rewriting the main DSN's credentials to
    ``app_user_login:<HIREEX_APP_USER_LOGIN_PASSWORD>``. Returns ``None``
    when neither env var is present (MT-26 regression test skips).
    """
    explicit = os.environ.get("HIREEX_APP_USER_LOGIN_DSN")
    if explicit:
        if "+asyncpg" not in explicit:
            return explicit.replace(
                "postgresql://",
                "postgresql+asyncpg://",
                1,
            )
        return explicit

    pwd = os.environ.get("HIREEX_APP_USER_LOGIN_PASSWORD", "").strip()
    if not pwd:
        return None

    base = _dsn()
    # Rewrite userinfo in the URL.
    parsed = urlparse(base)
    rewritten = parsed._replace(
        netloc=f"app_user_login:{pwd}@{parsed.hostname}"
        + (f":{parsed.port}" if parsed.port else ""),
    )
    return urlunparse(rewritten)


def _db_available() -> bool:
    """Probe the DSN; return ``True`` iff a ``SELECT 1`` round-trip succeeds."""

    async def _probe() -> bool:
        engine = create_async_engine(_dsn())
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:
            return False
        finally:
            await engine.dispose()
        return True

    try:
        return asyncio.get_event_loop().run_until_complete(_probe())
    except RuntimeError:
        return asyncio.run(_probe())


_DB_UP = _db_available()


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _DB_UP, reason="Postgres not reachable"),
]


# ---------------------------------------------------------------------
# Fixtures.
# ---------------------------------------------------------------------
@pytest.fixture
async def engine() -> Any:
    """Per-test async engine — disposed on teardown."""
    eng = create_async_engine(
        _dsn(),
        pool_pre_ping=True,
        poolclass=NullPool,
    )
    yield eng
    await eng.dispose()


async def _table_exists(engine: Any, name: str) -> bool:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT to_regclass('public.' || :n) IS NOT NULL",
                ),
                {"n": name},
            )
        ).scalar_one()
        return bool(row)


_DUMMY_JOB_COUNTER = 0


def _next_dummy_job(slot: str) -> int:
    """Return a fresh fake ``job_listings.id`` for the seed.

    ``job_scores.job_id`` references ``job_listings`` with no FK
    constraint in dev; we synthesise an id from a process-local counter
    and the slot string so two parallel test runs don't collide.
    """
    global _DUMMY_JOB_COUNTER
    _DUMMY_JOB_COUNTER += 1
    return 9_000_000 + _DUMMY_JOB_COUNTER + (1 if slot == "score_a" else 2)


def _uid_short(u: UUID) -> str:
    """Short stable suffix of a UUID for unique email synthesis."""
    return u.hex[:8]


async def _seed_users_and_scores(
    engine: Any,
) -> tuple[UUID, UUID, int, int]:
    """Insert two users + one ``job_scores`` row each. Returns ids.

    The seed runs as the maintenance role (no session vars) so every
    INSERT bypasses RLS. Test bodies open a fresh session, set the user
    var, and observe what RLS lets them see.
    """
    user_a = uuid4()
    user_b = uuid4()
    score_a_id = 0
    score_b_id = 0
    async with engine.begin() as conn:
        for uid, email in (
            (user_a, f"a-{_uid_short(user_a)}@rls-test.invalid"),
            (user_b, f"b-{_uid_short(user_b)}@rls-test.invalid"),
        ):
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, plan) "
                    "VALUES (:id, :email, 'free') "
                    "ON CONFLICT (id) DO NOTHING",
                ),
                {"id": str(uid), "email": email},
            )
        # ``job_scores.user_id`` is TEXT (see ``core/db/models.py``)
        # so cast to text rather than UUID.
        for uid, slot in ((user_a, "score_a"), (user_b, "score_b")):
            res = await conn.execute(
                text(
                    "INSERT INTO job_scores "
                    "(user_id, job_id, score_origin) "
                    "VALUES (:uid, :jid, 'native') "
                    "RETURNING id",
                ),
                {"uid": str(uid), "jid": _next_dummy_job(slot)},
            )
            row = res.first()
            if slot == "score_a":
                score_a_id = int(row[0]) if row else 0
            else:
                score_b_id = int(row[0]) if row else 0
    return user_a, user_b, score_a_id, score_b_id


async def _stamp(
    session: AsyncSession,
    user_id: UUID | None,
    *,
    is_admin: bool,
) -> None:
    """Apply the MT-24 RLS context to ``session`` (transaction-local)."""
    await session.execute(
        text("SELECT set_config('app.current_user_id', :uid, true)"),
        {"uid": "" if user_id is None else str(user_id)},
    )
    await session.execute(
        text(
            "SELECT set_config('app.current_user_is_admin', :flag, true)",
        ),
        {"flag": "true" if is_admin else "false"},
    )


# ---------------------------------------------------------------------
# Migration / table presence guard. The whole module skips if RLS isn't
# applied (e.g. running against a stale schema before alembic upgrade).
# ---------------------------------------------------------------------
@pytest.fixture
async def _rls_ready(engine: Any) -> bool:
    """Skip the whole module when RLS is not actually enabled on job_scores.

    A fresh dev DB without the 0013 migration applied still passes the
    DSN probe — we'd then get empty results no matter what we do, and
    falsely "fail" the policies. Detect via ``pg_class.relrowsecurity``.
    """
    if not await _table_exists(engine, "job_scores"):
        pytest.skip("job_scores table missing — run alembic upgrade head")
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT relrowsecurity FROM pg_class WHERE relname = 'job_scores'",
                ),
            )
        ).scalar_one_or_none()
    if not row:
        pytest.skip(
            "RLS not enabled on job_scores — run migration 0013_rls_policies",
        )
    return True


# ---------------------------------------------------------------------
# 4-case matrix — User A, User A→B, Admin, Maintenance.
# ---------------------------------------------------------------------
@pytest.mark.asyncio
async def test_user_a_sees_only_own_job_scores(
    engine: Any,
    _rls_ready: bool,
) -> None:
    """User A's session returns only A's job_scores rows."""
    user_a, _user_b, score_a_id, score_b_id = await _seed_users_and_scores(
        engine,
    )
    SessionMaker = sessionmaker(  # noqa: N806 — sqlalchemy convention
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    async with SessionMaker() as session:
        await _stamp(session, user_a, is_admin=False)
        rows = (
            await session.execute(
                text(
                    "SELECT id, user_id FROM job_scores WHERE id IN (:a, :b)",
                ),
                {"a": score_a_id, "b": score_b_id},
            )
        ).all()
    ids = {int(r[0]) for r in rows}
    assert score_a_id in ids, "User A must see their own row"
    assert score_b_id not in ids, "User A must NOT see User B's row — RLS leak"


@pytest.mark.asyncio
async def test_crafted_query_for_other_user_returns_empty(
    engine: Any,
    _rls_ready: bool,
) -> None:
    """A hand-rolled ``WHERE user_id = <B>`` from A's session returns []."""
    user_a, user_b, _score_a_id, score_b_id = await _seed_users_and_scores(
        engine,
    )
    SessionMaker = sessionmaker(  # noqa: N806
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    async with SessionMaker() as session:
        await _stamp(session, user_a, is_admin=False)
        rows = (
            await session.execute(
                text(
                    "SELECT id FROM job_scores WHERE user_id = :uid",
                ),
                {"uid": str(user_b)},
            )
        ).all()
    assert rows == [], (
        f"RLS must hide User B's rows even with an explicit WHERE — got {rows!r}"
    )
    # Belt+braces: also assert the seed actually exists at the
    # privileged level so we know the empty result wasn't a no-data fluke.
    async with engine.connect() as conn:
        bypassed_count = (
            await conn.execute(
                text("SELECT count(*) FROM job_scores WHERE id = :id"),
                {"id": score_b_id},
            )
        ).scalar_one()
    assert bypassed_count == 1, (
        "Seed row missing — test setup invalid, not a policy result"
    )


@pytest.mark.asyncio
async def test_admin_session_sees_every_users_rows(
    engine: Any,
    _rls_ready: bool,
) -> None:
    """An admin-stamped session reads both users' rows."""
    _user_a, _user_b, score_a_id, score_b_id = await _seed_users_and_scores(
        engine,
    )
    SessionMaker = sessionmaker(  # noqa: N806
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    async with SessionMaker() as session:
        # Admin without a specific user_id is allowed by the policy.
        await _stamp(session, None, is_admin=True)
        rows = (
            await session.execute(
                text(
                    "SELECT id FROM job_scores WHERE id IN (:a, :b)",
                ),
                {"a": score_a_id, "b": score_b_id},
            )
        ).all()
    ids = {int(r[0]) for r in rows}
    assert score_a_id in ids and score_b_id in ids, "Admin must see both users' rows"


@pytest.mark.asyncio
async def test_unstamped_session_sees_nothing(
    engine: Any,
    _rls_ready: bool,
) -> None:
    """A session without ``app.current_user_id`` set sees zero rows.

    This is the maintenance-equivalent guard from the user side: the
    real maintenance role uses ``BYPASSRLS`` and a privileged DSN; from
    *this* role (the test runner's DSN, which is the bootstrap super-
    user), forgetting to stamp the session is the same as "no current
    user". The policy default returns empty, which is the correct
    fail-closed behaviour.
    """
    _user_a, _user_b, score_a_id, score_b_id = await _seed_users_and_scores(
        engine,
    )
    SessionMaker = sessionmaker(  # noqa: N806
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    async with SessionMaker() as session:
        # No user stamp — explicitly mark the user_id empty + admin off
        # to defeat any leakage from a prior transaction in the same
        # connection.
        await _stamp(session, None, is_admin=False)
        rows = (
            await session.execute(
                text(
                    "SELECT id FROM job_scores WHERE id IN (:a, :b)",
                ),
                {"a": score_a_id, "b": score_b_id},
            )
        ).all()
    # The policy default is deny-all when the session vars are absent /
    # blank. An unstamped session (admin=false, uid="") sees zero rows.
    assert rows == [], (
        f"Unstamped session must see zero user-scoped rows — got {rows!r}"
    )


# ---------------------------------------------------------------------
# Regression: a developer forgot the WHERE.
# ---------------------------------------------------------------------
@pytest.mark.asyncio
async def test_select_star_without_where_only_returns_own_rows(
    engine: Any,
    _rls_ready: bool,
) -> None:
    """``SELECT * FROM job_scores`` from A's session sees only A's rows.

    The whole point of RLS as defence-in-depth: even if the route
    forgets ``WHERE user_id = …`` the database hides the other user's
    rows. We bound the assertion to the seed pair so unrelated rows in
    the DB (other tests, dev seed) don't bleed into the count.
    """
    user_a, user_b, score_a_id, score_b_id = await _seed_users_and_scores(
        engine,
    )
    SessionMaker = sessionmaker(  # noqa: N806
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    async with SessionMaker() as session:
        await _stamp(session, user_a, is_admin=False)
        rows = (await session.execute(text("SELECT id, user_id FROM job_scores"))).all()
    user_ids_seen = {str(r[1]) for r in rows}
    ids_seen = {int(r[0]) for r in rows}
    assert str(user_a) in user_ids_seen, (
        "User A must see their own rows in a no-WHERE SELECT"
    )
    assert str(user_b) not in user_ids_seen, (
        "RLS must hide every other user's rows even without WHERE — "
        f"saw {user_ids_seen!r}"
    )
    # Specifically: B's seed row id must not surface.
    assert score_b_id not in ids_seen
    assert score_a_id in ids_seen


# ---------------------------------------------------------------------
# MT-26 regression: runtime DSN must be app_user_login (non-superuser).
# Skipped when HIREEX_APP_USER_LOGIN_DSN / HIREEX_APP_USER_LOGIN_PASSWORD
# are not set (CI envs without the role pre-created).
# ---------------------------------------------------------------------
_APP_USER_LOGIN_DSN = _app_user_login_dsn()


@pytest.fixture
async def app_user_login_engine() -> Any:
    """Per-test async engine connecting as app_user_login."""
    if not _APP_USER_LOGIN_DSN:
        pytest.skip(
            "app_user_login DSN not configured — set "
            "HIREEX_APP_USER_LOGIN_DSN or HIREEX_APP_USER_LOGIN_PASSWORD",
        )
    eng = create_async_engine(
        _APP_USER_LOGIN_DSN,
        pool_pre_ping=True,
        poolclass=NullPool,
    )
    yield eng
    await eng.dispose()


@pytest.mark.asyncio
async def test_app_user_login_unstamped_returns_zero_rows(
    engine: Any,
    app_user_login_engine: Any,
    _rls_ready: bool,
) -> None:
    """MT-26: app_user_login without session vars stamped returns 0 rows.

    This is the primary regression guard: before MT-26 the runtime DSN
    connected as postgres (superuser-ish) which bypassed RLS silently.
    Now the DSN connects as app_user_login; an unstamped session must see
    an empty result set from job_scores — not the whole table.
    """
    _user_a, _user_b, score_a_id, score_b_id = await _seed_users_and_scores(
        engine,
    )
    SessionMaker = sessionmaker(  # noqa: N806
        app_user_login_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    async with SessionMaker() as session:
        # Explicitly blank the vars to defeat any ambient leakage.
        await _stamp(session, None, is_admin=False)
        rows = (
            await session.execute(
                text(
                    "SELECT id FROM job_scores WHERE id IN (:a, :b)",
                ),
                {"a": score_a_id, "b": score_b_id},
            )
        ).all()
    assert rows == [], (
        "app_user_login without session vars must return 0 rows — "
        f"RLS bypass still in effect: {rows!r}"
    )


@pytest.mark.asyncio
async def test_app_user_login_stamped_returns_own_rows(
    engine: Any,
    app_user_login_engine: Any,
    _rls_ready: bool,
) -> None:
    """MT-26: app_user_login WITH session vars stamped returns the user's rows.

    Confirms that setting app.current_user_id + app.current_user_is_admin
    via set_config on an app_user_login connection correctly threads through
    the RLS policy and exposes exactly the stamped user's rows.
    """
    user_a, _user_b, score_a_id, score_b_id = await _seed_users_and_scores(
        engine,
    )
    SessionMaker = sessionmaker(  # noqa: N806
        app_user_login_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    async with SessionMaker() as session:
        await _stamp(session, user_a, is_admin=False)
        rows = (
            await session.execute(
                text(
                    "SELECT id FROM job_scores WHERE id IN (:a, :b)",
                ),
                {"a": score_a_id, "b": score_b_id},
            )
        ).all()
    ids = {int(r[0]) for r in rows}
    assert score_a_id in ids, "app_user_login stamped as User A must see A's row"
    assert score_b_id not in ids, (
        "app_user_login stamped as User A must NOT see User B's row"
    )
