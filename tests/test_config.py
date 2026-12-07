from __future__ import annotations

from urllib.parse import urlsplit

import pytest

from app.config import load_settings


def _host(url: str) -> str | None:
    return urlsplit(url).hostname


def test_runtime_modes_validate_exposure() -> None:
    lite = load_settings({})
    assert lite.local_single_user is True
    assert lite.allow_remote is False
    assert lite.jwt_secret is None
    assert _host(lite.database_url) == "127.0.0.1"
    assert _host(lite.redis_url) == "127.0.0.1"
    assert set(lite.allowed_hosts) == {"localhost", "127.0.0.1", "::1"}

    with pytest.raises(ValueError, match="^remote access requires authenticated mode$"):
        load_settings({"HIREEX_ALLOW_REMOTE": "true"})

    with pytest.raises(ValueError, match="^remote access requires authenticated mode$"):
        load_settings(
            {
                "HIREEX_ALLOW_REMOTE": "true",
                "HIREEX_LOCAL_SINGLE_USER": "true",
                "HIREEX_JWT_SECRET": "not-enough-in-passwordless-mode",
            }
        )

    production = load_settings(
        {
            "HIREEX_LOCAL_SINGLE_USER": "false",
            "HIREEX_ALLOW_REMOTE": "true",
            "HIREEX_ALLOWED_HOSTS": "hireex.ai",
        }
    )
    assert production.local_single_user is False
    assert production.allow_remote is True
    assert production.jwt_secret is None
    with pytest.raises(ValueError, match="JWT secret"):
        production.validate_for_startup()


def test_load_settings_uses_explicit_mapping_and_validates_values() -> None:
    settings = load_settings(
        {
            "HIREEX_DATABASE_URL": "postgresql+asyncpg://hireex@db.internal/hireex",
            "HIREEX_REDIS_URL": "redis://redis.internal:6379/1",
            "HIREEX_LOCAL_SINGLE_USER": "false",
            "HIREEX_ALLOW_REMOTE": "true",
            "HIREEX_ALLOWED_HOSTS": "hireex.ai, app.hireex.ai",
            "HIREEX_JWT_SECRET": "runtime-secret",
        }
    )
    assert settings.database_url == "postgresql+asyncpg://hireex@db.internal/hireex"
    assert settings.redis_url == "redis://redis.internal:6379/1"
    assert settings.allowed_hosts == ("hireex.ai", "app.hireex.ai")
    assert settings.validate_for_startup() is True

    with pytest.raises(ValueError, match="HIREEX_ALLOW_REMOTE"):
        load_settings({"HIREEX_ALLOW_REMOTE": "sometimes"})

    with pytest.raises(ValueError, match="loopback"):
        load_settings({"HIREEX_ALLOWED_HOSTS": "hireex.ai"})
