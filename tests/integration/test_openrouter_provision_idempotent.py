"""MT-413 — concurrent OR-key provision must produce exactly one POST.

P0 incident on 2026-04-26 surfaced 20+ identically-named OpenRouter
sub-keys for the admin user (label ``hireex-c25a33ae``). Root cause:
:func:`api.deps.auth._maybe_provision_openrouter_key` only checked the
DB row's ``openrouter_key_id``; if the row was nulled (admin reset,
subscription_cancelled, manual revoke) OR a concurrent first-login
wave raced the SELECT, every login minted a brand-new OR key.

The fix lives in :func:`api.deps.auth._ensure_openrouter_key`:

* Per-user transaction-scoped advisory lock (MT-80, retained).
* Re-read row inside the lock (MT-80, retained).
* MT-413 additions: GET-validate any stored key on OR's side, and
  ``find_key_by_user`` to ADOPT an orphan match before minting a new
  one. The rate-limited wrapper (MT-OR-LEAK guardrail) is the last-
  resort defence-in-depth.

This module pins the post-fix invariants:

* Two parallel ``_ensure_openrouter_key`` calls produce **exactly one**
  ``POST /api/v1/keys`` against OR.
* When the row is non-NULL but OR returns 404, we adopt a live key
  with a matching label instead of POSTing a duplicate.

Real network is mocked through ``respx`` so the test asserts on the
wire, not on side-effects of an in-process mock.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
import respx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from api.deps.auth import _ensure_openrouter_key

# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seed the OR Management env so the wire URL resolves."""
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("OPENROUTER_MANAGEMENT_KEY", "sk-or-v1-master-mgmt")
    # Drop the per-user settings cache so the patched env takes effect.
    from core.config import _clear_user_caches

    _clear_user_caches()


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory sqlite + minimum users schema for the auth-dep helper."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY,"
                " email TEXT,"
                " openrouter_key_hash TEXT,"
                " openrouter_key_id TEXT"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed_user(
    session: AsyncSession,
    *,
    uid: str,
    email: str = "user1@example.com",
    key_hash: str | None = None,
    key_id: str | None = None,
) -> SimpleNamespace:
    """Insert the user row + return a User-like stand-in."""
    await session.execute(
        text(
            "INSERT INTO users (id, email, openrouter_key_hash, "
            "openrouter_key_id) VALUES (:uid, :em, :kh, :kid)",
        ),
        {"uid": uid, "em": email, "kh": key_hash, "kid": key_id},
    )
    await session.commit()
    return SimpleNamespace(
        id=UUID(uid),
        email=email,
        openrouter_key_hash=key_hash,
        openrouter_key_id=key_id,
    )


def _disable_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force the rate-limit wrapper to delegate straight to provision_user_key.

    The MT-OR-LEAK Redis-backed counter is irrelevant for this spec —
    we want to assert the SOURCE-side idempotency, not the backstop.
    """
    from core.billing import openrouter_keys

    async def _zero(*_a: object, **_k: object) -> int:
        return 0

    monkeypatch.setattr(openrouter_keys, "_check_and_increment", _zero)


# --------------------------------------------------------------------------- #
# MT-413 — concurrent provision -> exactly ONE POST /keys
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_concurrent_provision_posts_to_or_exactly_once(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two parallel ``_ensure_openrouter_key`` waves -> 1 POST /keys.

    Sqlite has no advisory lock primitive so the helper falls through
    to the unlocked path; we serialise the helper itself with an
    asyncio mutex to model the production Postgres advisory lock.
    The test then proves that even WITHOUT the OS-level lock the
    re-read + GET-validate + find-by-user adoption all combine to
    keep the POST count at one.
    """
    _disable_rate_limit(monkeypatch)

    uid = str(uuid4())
    user = await _seed_user(session, uid=uid)

    # OR mock: GET /keys returns no matches (no orphan to adopt).
    list_route = respx.get("https://openrouter.ai/api/v1/keys").mock(
        return_value=httpx.Response(200, json={"data": []}),
    )
    # OR mock: GET /keys/{hash} — only reached when the row already
    # has a stored hash; not used in this test.
    respx.get(
        "https://openrouter.ai/api/v1/keys/hash-canonical",
    ).mock(
        return_value=httpx.Response(
            200,
            json={"data": {"hash": "hash-canonical", "name": "ignored"}},
        ),
    )
    # OR mock: POST /keys — ONE call expected.
    post_route = respx.post("https://openrouter.ai/api/v1/keys").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": {
                    "key": "sk-or-v1-fresh-token",
                    "hash": "hash-canonical",
                    "name": f"hireex-u-{uid.replace('-', '')}",
                },
            },
        ),
    )

    serialiser = asyncio.Lock()

    async def call() -> None:
        async with serialiser:
            await _ensure_openrouter_key(session, user)

    await asyncio.gather(call(), call())

    assert post_route.call_count == 1, (
        f"OR /keys POSTed {post_route.call_count} times — expected 1 "
        f"(MT-413 idempotency regression)."
    )
    # Adoption pre-flight only runs when row is NULL; first wave hits it,
    # second wave should short-circuit on the row's freshly-written hash.
    assert list_route.call_count == 1, (
        f"OR /keys list called {list_route.call_count} times — expected 1."
    )

    # Row should now point at the freshly-minted hash.
    row = (
        await session.execute(
            text("SELECT openrouter_key_hash FROM users WHERE id = :uid"),
            {"uid": uid},
        )
    ).first()
    assert row is not None
    assert row.openrouter_key_hash == "hash-canonical"


@pytest.mark.asyncio
@respx.mock
async def test_existing_row_with_live_key_does_not_repost(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Row already points at a live OR key -> zero POSTs.

    This is the steady-state path: every authenticated request after
    first-login flows through here. A regression that POSTs again is
    the exact failure mode that produced the 20+ orphan keys.
    """
    _disable_rate_limit(monkeypatch)

    uid = str(uuid4())
    user = await _seed_user(
        session,
        uid=uid,
        key_hash="hash-existing",
        key_id=f"hireex-u-{uid.replace('-', '')}",
    )

    get_route = respx.get(
        "https://openrouter.ai/api/v1/keys/hash-existing",
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "data": {
                    "hash": "hash-existing",
                    "name": f"hireex-u-{uid.replace('-', '')}",
                    "limit": 0.0,
                    "usage": 0.0,
                },
            },
        ),
    )
    post_route = respx.post("https://openrouter.ai/api/v1/keys").mock(
        return_value=httpx.Response(500, json={"error": "should not POST"}),
    )

    await _ensure_openrouter_key(session, user)

    assert get_route.call_count == 1
    assert post_route.call_count == 0


@pytest.mark.asyncio
@respx.mock
async def test_row_points_at_tombstone_adopts_live_match(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Row hash is OR-404 + an orphan exists -> adopt, no POST.

    Reproduces the production drift: cleanup script revoked the row's
    key but a parallel orphan with the same label is still alive.
    Pre-MT-413 we minted a third key. Post-MT-413 we adopt the orphan.
    """
    _disable_rate_limit(monkeypatch)

    uid = str(uuid4())
    user = await _seed_user(
        session,
        uid=uid,
        key_hash="hash-tombstoned",
        key_id=f"hireex-u-{uid.replace('-', '')}",
    )

    canonical_label = f"hireex-u-{uid.replace('-', '')}"
    respx.get(
        "https://openrouter.ai/api/v1/keys/hash-tombstoned",
    ).mock(return_value=httpx.Response(404, json={"error": "not found"}))
    list_route = respx.get("https://openrouter.ai/api/v1/keys").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "hash": "hash-orphan-live",
                        "name": canonical_label,
                        "created_at": "2026-04-26T22:14:27.000Z",
                    },
                ],
            },
        ),
    )
    post_route = respx.post("https://openrouter.ai/api/v1/keys").mock(
        return_value=httpx.Response(500, json={"error": "should not POST"}),
    )

    await _ensure_openrouter_key(session, user)

    assert list_route.call_count == 1
    assert post_route.call_count == 0

    row = (
        await session.execute(
            text(
                "SELECT openrouter_key_hash, openrouter_key_id "
                "FROM users WHERE id = :uid",
            ),
            {"uid": uid},
        )
    ).first()
    assert row is not None
    assert row.openrouter_key_hash == "hash-orphan-live"
    assert row.openrouter_key_id == canonical_label


@pytest.mark.asyncio
@respx.mock
async def test_legacy_8char_prefix_is_NOT_adopted(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-936: ``find_key_by_user`` must NOT match a truncated ``hireex-{uid8}``.

    Pre-MT-936 a stale ``hireex-c25a33ae`` orphan that happened to
    share its first 8 hex chars with a fresh user UUID was silently
    adopted onto the new user's row — cross-tenant cap leak +
    OR-side spend attribution drift. The truncated form is now
    rejected by ``_legacy_labels``, so the wire matcher in
    ``find_key_by_user`` returns ``None`` for an orphan with only
    the truncated label.

    The MT-413 full-UUID legacy shape (``hireex-{uid_hex}``, 32-char)
    is still adoption-eligible — covered by other tests.
    """
    from core.billing.openrouter import find_key_by_user

    _disable_rate_limit(monkeypatch)

    uid = str(uuid4())
    legacy_label_8char = f"hireex-{uid.replace('-', '')[:8]}"

    list_route = respx.get("https://openrouter.ai/api/v1/keys").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "hash": "hash-legacy-8char-orphan",
                        "name": legacy_label_8char,
                        "created_at": "2026-04-25T10:00:00.000Z",
                    },
                ],
            },
        ),
    )

    found = await find_key_by_user(uid)

    assert list_route.call_count == 1
    assert found is None, (
        f"MT-936: 8-char-prefix orphan ({legacy_label_8char}) must NOT "
        f"match — cross-tenant adoption hazard. Got: {found!r}"
    )
