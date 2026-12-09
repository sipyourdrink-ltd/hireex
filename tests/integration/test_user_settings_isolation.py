"""MT-50: per-user user_settings isolation tests.

Verifies that ``save_user_settings`` / ``load_user_settings`` are keyed
on ``users.id`` and that one user's writes never bleed into another's row.

Skipped when ``HIREEX_TEST_DSN`` is absent (no live Postgres).
"""

from __future__ import annotations

import os
from uuid import uuid4

import pytest

pytestmark = [
    pytest.mark.skipif(
        "HIREEX_TEST_DSN" not in os.environ,
        reason="Live Postgres required (set HIREEX_TEST_DSN).",
    ),
    # not-available-in-this-version: the fixture needs a sync engine helper that is
    # not in this version.
    pytest.mark.skip(
        reason="not-available-in-this-version: the sync engine helper is not available in this version",
    ),
]


@pytest.fixture
def two_users(tmp_path):
    """Insert two synthetic users and return their UUIDs; clean up after."""
    from sqlalchemy import text
    from sqlmodel import Session

    from core.runners import agent_runner  # reuses the sync engine helper

    uid_a = uuid4()
    uid_b = uuid4()

    engine = agent_runner._sync_engine()
    with Session(engine) as session:
        for uid in (uid_a, uid_b):
            session.execute(
                text(
                    "INSERT INTO users (id, email, plan) "
                    "VALUES (:id, :email, 'free') ON CONFLICT (id) DO NOTHING",
                ),
                {"id": str(uid), "email": f"{uid}@mt50.test.invalid"},
            )
        session.commit()

    yield uid_a, uid_b

    # Teardown — cascades into user_settings via FK ON DELETE CASCADE.
    with Session(engine) as session:
        for uid in (uid_a, uid_b):
            session.execute(
                text("DELETE FROM users WHERE id = :id"),
                {"id": str(uid)},
            )
        session.commit()


def test_skip_onboarding_does_not_cross_user_boundary(two_users) -> None:
    """User A skipping onboarding must NOT set the flag for user B."""
    from core.settings_store import load_user_settings, save_user_settings

    uid_a, uid_b = two_users

    save_user_settings(uid_a, {"skipped_onboarding": True})

    assert load_user_settings(uid_a)["skipped_onboarding"] is True
    assert load_user_settings(uid_b)["skipped_onboarding"] is False, (
        "skipped_onboarding for user B must remain False after user A skips"
    )


def test_archetype_round_trip_is_per_user(two_users) -> None:
    """Writing archetype for user A does not affect user B; value round-trips."""
    from core.settings_store import load_user_settings, save_user_settings

    uid_a, uid_b = two_users

    save_user_settings(uid_a, {"archetype": "data_engineer"})

    assert load_user_settings(uid_a)["archetype"] == "data_engineer"
    assert load_user_settings(uid_b)["archetype"] is None, (
        "user B must see default archetype=None, not user A's value"
    )


def test_load_returns_defaults_when_no_row(two_users) -> None:
    """A user with no row gets a dict identical to _DEFAULTS."""
    from core.settings_store import _DEFAULTS, load_user_settings

    _, uid_b = two_users
    # uid_b has no user_settings row yet.
    settings = load_user_settings(uid_b)

    for key in _DEFAULTS:
        assert key in settings, f"key {key!r} missing from defaults fallback"
    assert settings["skipped_onboarding"] is False
    assert settings["archetype"] is None
