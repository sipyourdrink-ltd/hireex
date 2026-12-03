"""Unit tests for ``core.admin.invitations`` + ultra-admin matcher (MT-19).

Covers:

* :func:`is_ultra_admin_email` — case + whitespace insensitive,
  empty-email tolerance.
* The ``pending_invitations`` partial-unique index and the admin-console
  columns and seed are asserted against the baseline migration body
  (``tests/integration/test_alembic_baseline.py`` runs it on a database).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.admin import is_ultra_admin_email

# ----------------------------------------------------------------------------
# is_ultra_admin_email — case insensitive + whitespace tolerant
# ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("email", "allowlist", "expected"),
    [
        ("admin@example.com", ["admin@example.com"], True),
        ("ADMIN@EXAMPLE.COM", ["admin@example.com"], True),
        ("Admin@Example.COM", ["admin@example.com"], True),
        ("  admin@example.com  ", ["admin@example.com"], True),
        ("admin@example.com", ["ADMIN@EXAMPLE.COM"], True),
        ("second-admin@example.com", ["owner@example.com"], False),
        ("", ["admin@example.com"], False),
        (None, ["admin@example.com"], False),
        ("admin@example.com", [], False),
        ("admin@example.com", ["", None, "admin@example.com"], True),
    ],
)
def test_ultra_admin_matcher_is_case_insensitive(
    email: str | None,
    allowlist: list[str],
    expected: bool,
) -> None:
    """Case + whitespace + empty handling — single source of truth."""
    assert is_ultra_admin_email(email, allowlist) is expected  # type: ignore[arg-type]


# ----------------------------------------------------------------------------
# Pending-invitations partial-unique constraint (baseline migration shape)
# ----------------------------------------------------------------------------


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "core"
    / "db"
    / "migrations"
    / "versions"
    / "2026_12_02_0001_baseline.py"
)


@pytest.fixture(scope="module")
def migration_text() -> str:
    return _MIGRATION_PATH.read_text(encoding="utf-8")


def test_partial_unique_blocks_two_pending_rows(migration_text: str) -> None:
    """The baseline declares the partial-unique index that blocks dupes."""
    assert "CREATE TABLE public.pending_invitations (" in migration_text
    assert (
        "CREATE UNIQUE INDEX uq_pending_invitations_email_open "
        "ON public.pending_invitations USING btree (email) "
        "WHERE (status = 'pending'::text);"
    ) in migration_text


def test_migration_seeds_no_admin_users(migration_text: str) -> None:
    """No admin account is seeded: admins come only from the env allow-list."""
    assert "INSERT INTO public.users" not in migration_text
    assert "INSERT INTO users" not in migration_text
    seeds = migration_text.split("_SEED_ROWS")[1].split(
        "def _grant_statements", maxsplit=1
    )[0]
    assert "@" not in seeds


def test_migration_adds_is_ultra_admin_and_deleted_at(migration_text: str) -> None:
    """The admin-console users columns ship with the baseline."""
    users = migration_text.split("CREATE TABLE public.users (")[1].split(
        ");", maxsplit=1
    )[0]
    assert "is_ultra_admin boolean DEFAULT false NOT NULL" in users
    assert "deleted_at timestamp with time zone" in users


def test_migration_seeds_app_settings_mode_preflight(migration_text: str) -> None:
    """The mode key ships seeded to ``"preflight"`` so a fresh DB is gated."""
    assert (
        "INSERT INTO public.app_settings (key, value) "
        """VALUES ('mode', '"preflight"'::jsonb);"""
    ) in migration_text
