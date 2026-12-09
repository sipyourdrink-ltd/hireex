"""MT-116 unit tests: per-user dedup_cosine_threshold override fires.

`_resolve_threshold()` was zero-arg, so a tenant's persisted override in
`user_settings.dedup_cosine_threshold` never reached `nearest_neighbor`.
The fix threads `user_id` through `_resolve_threshold` and `semantic_lookup`.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from core import settings_store
from core.semantic import dedup


@pytest.fixture
def _stub_settings(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    """Patch the settings loader the dedup module imports lazily."""
    store: dict[str, dict] = {}

    def _fake(user_id=None):  # type: ignore[no-untyped-def]
        if user_id is None:
            return {"dedup_cosine_threshold": None}
        return store.get(str(user_id), {"dedup_cosine_threshold": None})

    monkeypatch.setattr(settings_store, "load_user_settings", _fake)
    return store


def test_user_override_wins_over_default(_stub_settings: dict) -> None:
    """A tenant's persisted threshold beats `_DEFAULT_COSINE`."""
    uid = uuid4()
    _stub_settings[str(uid)] = {"dedup_cosine_threshold": 0.99}
    assert dedup._resolve_threshold(None, user_id=str(uid)) == 0.99


def test_caller_value_still_wins_over_user_setting(_stub_settings: dict) -> None:
    """An explicit caller arg beats every fallback (operational override)."""
    uid = uuid4()
    _stub_settings[str(uid)] = {"dedup_cosine_threshold": 0.99}
    assert dedup._resolve_threshold(0.80, user_id=str(uid)) == 0.80


def test_user_a_threshold_does_not_leak_to_user_b(_stub_settings: dict) -> None:
    """Alice's loose 0.99 threshold must not reach Bob's resolution."""
    a, b = uuid4(), uuid4()
    _stub_settings[str(a)] = {"dedup_cosine_threshold": 0.99}
    _stub_settings[str(b)] = {"dedup_cosine_threshold": 0.93}
    assert dedup._resolve_threshold(None, user_id=str(a)) == 0.99
    assert dedup._resolve_threshold(None, user_id=str(b)) == 0.93


def test_zero_user_id_falls_back_to_default(_stub_settings: dict) -> None:
    """No `user_id` returns `_DEFAULT_COSINE` (legacy unscoped callers)."""
    assert dedup._resolve_threshold(None, user_id=None) == dedup._DEFAULT_COSINE


def test_missing_setting_falls_back_to_default(_stub_settings: dict) -> None:
    """A tenant with no override gets the module default."""
    uid = uuid4()
    _stub_settings[str(uid)] = {}  # no key set
    assert dedup._resolve_threshold(None, user_id=str(uid)) == dedup._DEFAULT_COSINE
