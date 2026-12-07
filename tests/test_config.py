from __future__ import annotations

from pathlib import Path

import pytest

from app.config import (
    DEFAULT_DATABASE_URL,
    DEFAULT_REDIS_URL,
    Settings,
    load_settings,
)

VALID_SECRET = "n" * 40


def test_runtime_modes_validate_exposure(tmp_path) -> None:
    lite = load_settings({})
    assert lite.local_single_user is True
    assert lite.allow_remote is False
    assert lite.jwt_secret is None
    assert lite.database_url == DEFAULT_DATABASE_URL
    assert lite.redis_url == DEFAULT_REDIS_URL
    assert lite.allowed_hosts == ("localhost", "127.0.0.1", "::1")

    with pytest.raises(ValueError, match="^remote access requires authenticated mode$"):
        load_settings({"HIREEX_ALLOW_REMOTE": "true"})

    with pytest.raises(ValueError, match="^remote access requires authenticated mode$"):
        load_settings(
            {
                "HIREEX_ALLOW_REMOTE": "true",
                "HIREEX_LOCAL_SINGLE_USER": "true",
                "HIREEX_JWT_SECRET": VALID_SECRET,
            }
        )

    with pytest.raises(ValueError, match="^remote access requires authenticated mode$"):
        Settings(allow_remote=True, jwt_secret=VALID_SECRET)

    with pytest.raises(ValueError, match="^remote access requires authenticated mode$"):
        Settings(allow_remote=True, jwt_secret="short")

    with pytest.raises(ValueError, match="JWT secret"):
        Settings(local_single_user=False)

    with pytest.raises(ValueError, match="JWT secret"):
        load_settings(
            {
                "HIREEX_LOCAL_SINGLE_USER": "false",
                "HIREEX_ALLOW_REMOTE": "true",
                "HIREEX_ALLOWED_HOSTS": "hireex.ai",
            }
        )

    authenticated = load_settings(
        {
            "HIREEX_LOCAL_SINGLE_USER": "false",
            "HIREEX_ALLOW_REMOTE": "true",
            "HIREEX_ALLOWED_HOSTS": "hireex.ai",
            "HIREEX_JWT_SECRET": VALID_SECRET,
            "HIREEX_DATA_DIR": str(tmp_path / "data"),
        }
    )
    assert authenticated.local_single_user is False
    assert authenticated.data_dir == tmp_path / "data"
    assert authenticated.allow_remote is True
    assert authenticated.validate_for_startup() is None


def test_direct_settings_construction_normalizes_and_validates_hosts() -> None:
    settings = Settings(allowed_hosts=("[::1]", "LOCALHOST", "localhost", "127.0.0.1"))
    assert settings.allowed_hosts == ("::1", "localhost", "127.0.0.1")

    for bad_host in ("*", "*.hireex.ai", "[example.com]", "evil host", "hireex.ai/path"):
        with pytest.raises(ValueError, match="allowed host"):
            Settings(allowed_hosts=(bad_host,))

    with pytest.raises(ValueError, match="allowed host"):
        Settings(allowed_hosts=())

    with pytest.raises(ValueError, match="loopback"):
        Settings(allowed_hosts=("hireex.ai",))


def test_jwt_secret_is_validated_without_being_altered() -> None:
    for bad_secret in ("", "   ", " short", "short"):
        with pytest.raises(ValueError):
            Settings(jwt_secret=bad_secret)

    with pytest.raises(ValueError, match="at least 32"):
        Settings(jwt_secret="short-but-secret-value")

    valid = Settings(jwt_secret="a" * 32)
    assert valid.jwt_secret == "a" * 32

    with pytest.raises(ValueError, match="whitespace"):
        Settings(jwt_secret=f" {'a' * 32}")

    with pytest.raises(ValueError):
        load_settings({"HIREEX_JWT_SECRET": "   "})


def test_secrets_do_not_appear_in_repr_or_errors(tmp_path) -> None:
    jwt_secret = "jwt-secret-value-" + "j" * 32
    db_password = "db-password-value-" + "d" * 32
    authenticated = Settings(
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("hireex.ai",),
        jwt_secret=jwt_secret,
        database_url=f"postgresql+asyncpg://hireex:{db_password}@db.internal/hireex",
        data_dir=tmp_path / "data",
    )
    rendered = repr(authenticated)
    assert jwt_secret not in rendered
    assert db_password not in rendered
    assert str(tmp_path) not in rendered

    with pytest.raises(ValueError) as url_error:
        load_settings({"HIREEX_DATABASE_URL": f"postgresql+asyncpg://hireex:{db_password}@/broken"})
    assert db_password not in str(url_error.value)
    assert "broken" not in str(url_error.value)

    with pytest.raises(ValueError) as bool_error:
        load_settings({"HIREEX_ALLOW_REMOTE": "yes-please"})
    assert "yes-please" not in str(bool_error.value)

    with pytest.raises(ValueError) as secret_error:
        Settings(jwt_secret="short-but-secret-value")
    assert "short-but-secret-value" not in str(secret_error.value)


def test_load_settings_uses_only_the_explicit_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIREEX_DATABASE_URL", "postgresql+asyncpg://ambient:env@remote/db")
    monkeypatch.setenv("HIREEX_REDIS_URL", "redis://ambient-env:6379/9")
    monkeypatch.setenv("HIREEX_ALLOW_REMOTE", "true")
    monkeypatch.setenv("HIREEX_JWT_SECRET", VALID_SECRET)

    settings = load_settings({})
    assert settings.database_url == DEFAULT_DATABASE_URL
    assert settings.redis_url == DEFAULT_REDIS_URL
    assert settings.allow_remote is False
    assert settings.jwt_secret is None


def test_load_settings_parses_overrides_and_rejects_malformed_values() -> None:
    settings = load_settings(
        {
            "HIREEX_DATABASE_URL": "postgresql+asyncpg://hireex@db.internal/hireex",
            "HIREEX_REDIS_URL": "redis://redis.internal:6379/1",
            "HIREEX_LOCAL_SINGLE_USER": "false",
            "HIREEX_ALLOW_REMOTE": "true",
            "HIREEX_ALLOWED_HOSTS": "hireex.ai, app.hireex.ai",
            "HIREEX_JWT_SECRET": VALID_SECRET,
            "HIREEX_DATA_DIR": "/srv/hireex/data",
        }
    )
    assert settings.database_url == "postgresql+asyncpg://hireex@db.internal/hireex"
    assert settings.redis_url == "redis://redis.internal:6379/1"
    assert settings.allowed_hosts == ("hireex.ai", "app.hireex.ai")
    assert settings.data_dir == Path("/srv/hireex/data")

    with pytest.raises(ValueError, match="HIREEX_ALLOW_REMOTE"):
        load_settings({"HIREEX_ALLOW_REMOTE": "sometimes"})

    with pytest.raises(ValueError, match="loopback"):
        load_settings({"HIREEX_ALLOWED_HOSTS": "hireex.ai"})

    for bad_url in (
        "not-a-url",
        "postgresql+asyncpg://",
        "postgresql+asyncpg://hireex@:bad/hireex",
    ):
        with pytest.raises(ValueError, match="database_url"):
            load_settings({"HIREEX_DATABASE_URL": bad_url})
