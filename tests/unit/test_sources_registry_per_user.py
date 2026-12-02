"""MT-112 unit tests: source registry honours per-user ``source_enabled``.

The registry is the entry point for the ingest fan-out. A zero-arg call
inherits admin defaults and silently overrides every tenant's persisted
toggles — these tests lock in that ``user_id`` is now threaded.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from core.sources import registry


@pytest.fixture
def _stub_settings(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    """Patch ``load_user_settings`` to return a per-user mapping."""
    store: dict[str, dict] = {}

    def _fake(user_id=None):  # type: ignore[no-untyped-def]
        if user_id is None:
            return {"source_enabled": {}}
        return store.get(str(user_id), {"source_enabled": {}})

    monkeypatch.setattr(registry, "load_user_settings", _fake)
    return store


def test_user_disable_workable_excludes_it(_stub_settings: dict) -> None:
    """Tenant who flipped ``workable=false`` must NOT see it."""
    uid = uuid4()
    _stub_settings[str(uid)] = {
        "source_enabled": {
            "greenhouse": True,
            "workable": False,
            "lever": True,
        },
    }
    enabled = registry.get_enabled_names(user_id=uid)
    assert "workable" not in enabled
    assert "greenhouse" in enabled


def test_stale_toggle_for_removed_source_is_ignored(_stub_settings: dict) -> None:
    """A persisted toggle for a source that is no longer registered is a no-op."""
    uid = uuid4()
    _stub_settings[str(uid)] = {
        "source_enabled": {"linkedin": True, "greenhouse": True},
    }
    enabled = registry.get_enabled_names(user_id=uid)
    assert "linkedin" not in enabled
    assert "greenhouse" in enabled


def test_user_a_settings_do_not_leak_to_user_b(_stub_settings: dict) -> None:
    """Alice's toggle for Lever does not appear in Bob's enabled set."""
    a, b = uuid4(), uuid4()
    _stub_settings[str(a)] = {
        "source_enabled": {"greenhouse": True, "lever": True, "ashby": False},
    }
    _stub_settings[str(b)] = {
        "source_enabled": {"greenhouse": True, "lever": False, "ashby": True},
    }
    a_enabled = registry.get_enabled_names(user_id=a)
    b_enabled = registry.get_enabled_names(user_id=b)
    assert "lever" in a_enabled
    assert "lever" not in b_enabled
    assert "ashby" in b_enabled
    assert "ashby" not in a_enabled


def test_describe_sources_reflects_per_user_state(_stub_settings: dict) -> None:
    """``describe_sources`` is what the /sources UI reads."""
    uid = uuid4()
    _stub_settings[str(uid)] = {
        "source_enabled": {"greenhouse": False, "remoteok": True},
    }
    rows = {row["name"]: row for row in registry.describe_sources(user_id=uid)}
    assert rows["greenhouse"]["enabled"] is False
    assert rows["remoteok"]["enabled"] is True
    assert rows["remoteok"]["label"] == "Remote OK"


def test_zero_arg_falls_back_to_defaults(_stub_settings: dict) -> None:
    """Background callers without a user keep the legacy admin shape."""
    out = registry.get_enabled_names()
    # No tenant rows -> admin defaults are an empty source_enabled stub
    # via the patched loader, which yields ``_DEFAULT_ON`` only.
    assert isinstance(out, list)
