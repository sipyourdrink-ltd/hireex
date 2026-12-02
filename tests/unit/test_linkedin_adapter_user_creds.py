"""MT-115 unit tests: LinkedIn adapter resolves creds per tenant.

The static `_resolve_credentials()` ignored `user_id`, so every tenant
landed on the operator's master env vars. The fix drops `@staticmethod`,
stores `user_id` on the instance, and reads `load_user_settings(user_id)`.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from core.sources.linkedin import adapter as linkedin_adapter


@pytest.fixture
def _stub_settings(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    """Stub the settings store so tests don't hit the DB."""
    store: dict[str, dict] = {}

    def _fake(user_id=None):  # type: ignore[no-untyped-def]
        if user_id is None:
            return {"linkedin_username": None, "linkedin_password": None}
        return store.get(str(user_id), {})

    monkeypatch.setattr(linkedin_adapter, "load_user_settings", _fake)
    return store


def test_per_user_username_wins_over_env(
    _stub_settings: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alice's stored row beats the operator's env vars."""
    monkeypatch.setenv("HIREEX_INGESTION__LINKEDIN_USERNAME", "ops@hireex.ai")
    monkeypatch.setenv("HIREEX_INGESTION__LINKEDIN_PASSWORD", "ops-secret")
    alice = uuid4()
    _stub_settings[str(alice)] = {
        "linkedin_username": "alice.real@example.com",
        "linkedin_password": "alice-secret",
    }
    a = linkedin_adapter.LinkedInAdapter(user_id=alice)
    creds = a._resolve_credentials()
    assert creds["username"] == "alice.real@example.com"
    assert creds["password"] == "alice-secret"


def test_user_a_and_user_b_get_distinct_creds(_stub_settings: dict) -> None:
    """Two adapters with different `user_id` must not cross-leak."""
    a, b = uuid4(), uuid4()
    _stub_settings[str(a)] = {
        "linkedin_username": "alice@example.com",
        "linkedin_password": "alice-pw",
    }
    _stub_settings[str(b)] = {
        "linkedin_username": "bob@example.com",
        "linkedin_password": "bob-pw",
    }
    creds_a = linkedin_adapter.LinkedInAdapter(user_id=a)._resolve_credentials()
    creds_b = linkedin_adapter.LinkedInAdapter(user_id=b)._resolve_credentials()
    assert creds_a["username"] == "alice@example.com"
    assert creds_b["username"] == "bob@example.com"
    assert creds_a["password"] != creds_b["password"]


def test_zero_arg_falls_back_to_env(
    _stub_settings: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No `user_id` keeps the legacy CLI/daemon path on env-var fallback."""
    monkeypatch.setenv("HIREEX_INGESTION__LINKEDIN_USERNAME", "ops@hireex.ai")
    monkeypatch.setenv("HIREEX_INGESTION__LINKEDIN_PASSWORD", "ops-secret")
    a = linkedin_adapter.LinkedInAdapter()
    creds = a._resolve_credentials()
    assert creds["username"] == "ops@hireex.ai"
    assert creds["password"] == "ops-secret"


def test_mask_username_masks_email_local_part() -> None:
    """The diagnostic log line must not leak the full address."""
    masked = linkedin_adapter._mask_username("alice@example.com")
    assert masked == "al***"
    assert "example.com" not in masked
