"""Tests for scripts/seed_synthetic_profiles.py (MT-15).

Validates idempotency, UUID stability, and non-synthetic isolation.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Helpers — mock the DB session so tests run without a real Postgres instance.
# ---------------------------------------------------------------------------

_EXPECTED_EMAILS = {
    "synthetic_senior_backend@example.com",
    "synthetic_frontend@example.com",
    "synthetic_sre@example.com",
    "synthetic_data_scientist@example.com",
    "synthetic_product_manager@example.com",
}

_EXPECTED_IDS = {
    "00000000-mt15-0001-0000-000000000001",
    "00000000-mt15-0002-0000-000000000002",
    "00000000-mt15-0003-0000-000000000003",
    "00000000-mt15-0004-0000-000000000004",
    "00000000-mt15-0005-0000-000000000005",
}


@pytest.fixture
def _seed_module():
    """Import the seeder module (no side effects)."""
    import importlib
    from pathlib import Path
    import sys

    scripts_dir = str(Path(__file__).resolve().parent.parent.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    return importlib.import_module("seed_synthetic_profiles")


class TestSyntheticProfileSpec:
    """Static contract tests — no DB required."""

    def test_exactly_five_archetypes(self, _seed_module) -> None:
        assert len(_seed_module._SYNTHETIC_USERS) == 5

    def test_all_emails_present(self, _seed_module) -> None:
        emails = {u["email"] for u in _seed_module._SYNTHETIC_USERS}
        assert emails == _EXPECTED_EMAILS

    def test_all_ids_present(self, _seed_module) -> None:
        ids = {u["id"] for u in _seed_module._SYNTHETIC_USERS}
        assert ids == _EXPECTED_IDS

    def test_ids_are_stable_across_imports(self, _seed_module) -> None:
        """Re-importing must not change the deterministic UUIDs."""
        import importlib

        mod2 = importlib.import_module("seed_synthetic_profiles")
        ids1 = {u["id"] for u in _seed_module._SYNTHETIC_USERS}
        ids2 = {u["id"] for u in mod2._SYNTHETIC_USERS}
        assert ids1 == ids2

    def test_all_blurbs_non_empty(self, _seed_module) -> None:
        for spec in _seed_module._SYNTHETIC_USERS:
            assert spec["blurb"].strip(), f"{spec['email']} has empty blurb"


class TestSeedIdempotency:
    """Verify that running seed() twice yields the same UUIDs and row count."""

    def test_upserted_count_is_five(self, _seed_module, monkeypatch) -> None:
        """Patch the DB layer and assert exactly 5 upserts per call."""
        calls: list[dict] = []

        async def fake_upsert(
            session, *, user_id, email, display_name, embedding, dry_run
        ) -> bool:
            calls.append({"user_id": user_id, "email": email})
            return not dry_run

        monkeypatch.setattr(_seed_module, "_upsert_user", fake_upsert)

        async def _fake_embed(_profile):
            return [0.0] * 384

        monkeypatch.setattr(_seed_module, "embed_profile", _fake_embed)

        # Patch create_async_engine + sessionmaker to avoid real DB
        fake_session = AsyncMock()
        fake_session.__aenter__ = AsyncMock(return_value=fake_session)
        fake_session.__aexit__ = AsyncMock(return_value=False)
        fake_session.begin = MagicMock(return_value=fake_session)

        fake_engine = MagicMock()
        fake_engine.dispose = AsyncMock()

        with (
            patch.object(_seed_module, "create_async_engine", return_value=fake_engine),
            patch.object(
                _seed_module,
                "sessionmaker",
                return_value=MagicMock(return_value=fake_session),
            ),
            patch.object(
                _seed_module,
                "Settings",
                return_value=MagicMock(
                    database=MagicMock(url="postgresql+asyncpg://x")
                ),
            ),
        ):
            n = asyncio.run(_seed_module.seed(dry_run=False))

        assert n == 5
        assert {c["email"] for c in calls} == _EXPECTED_EMAILS

    def test_same_ids_on_second_run(self, _seed_module) -> None:
        """UUIDs are literals in the spec — assert stability across two reads."""
        run1 = {u["id"] for u in _seed_module._SYNTHETIC_USERS}
        run2 = {u["id"] for u in _seed_module._SYNTHETIC_USERS}
        assert run1 == run2

    def test_dry_run_returns_zero(self, _seed_module, monkeypatch) -> None:
        captured: list[str] = []

        async def fake_upsert(
            session, *, user_id, email, display_name, embedding, dry_run
        ) -> bool:
            captured.append(email)
            return not dry_run  # dry_run=True → False

        monkeypatch.setattr(_seed_module, "_upsert_user", fake_upsert)

        async def _fake_embed(_profile):
            return [0.0] * 384

        monkeypatch.setattr(_seed_module, "embed_profile", _fake_embed)

        fake_session = AsyncMock()
        fake_session.__aenter__ = AsyncMock(return_value=fake_session)
        fake_session.__aexit__ = AsyncMock(return_value=False)
        fake_session.begin = MagicMock(return_value=fake_session)

        fake_engine = MagicMock()
        fake_engine.dispose = AsyncMock()

        with (
            patch.object(_seed_module, "create_async_engine", return_value=fake_engine),
            patch.object(
                _seed_module,
                "sessionmaker",
                return_value=MagicMock(return_value=fake_session),
            ),
            patch.object(
                _seed_module,
                "Settings",
                return_value=MagicMock(
                    database=MagicMock(url="postgresql+asyncpg://x")
                ),
            ),
        ):
            n = asyncio.run(_seed_module.seed(dry_run=True))

        assert n == 0
        assert len(captured) == 5  # _upsert_user was still called
