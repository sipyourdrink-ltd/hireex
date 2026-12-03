"""The host-service guard in ``tests/_service_guard.py``.

Pure checks over an explicit environment mapping: nothing here opens a
connection.
"""

from __future__ import annotations

import pytest

from tests import _service_guard as guard

# Throwaway containers on non-default ports (what a test run should use).
_SAFE = {
    "REDIS_URL": "redis://127.0.0.1:56379/0",
    "HIREEX_DATABASE__URL": "postgresql+asyncpg://postgres:pw@127.0.0.1:55432/hireex_ci",
}


def _services(env: dict[str, str]) -> list[tuple[str, str]]:
    return [(h.service, h.source) for h in guard.find_host_services(env)]


def test_throwaway_ports_pass() -> None:
    assert guard.find_host_services(dict(_SAFE)) == []


def test_unset_redis_url_uses_the_host_default_and_is_refused() -> None:
    env = {k: v for k, v in _SAFE.items() if k != "REDIS_URL"}
    assert _services(env) == [("redis", "REDIS_URL (unset: code default)")]


def test_unset_database_url_uses_the_host_default_and_is_refused() -> None:
    env = {k: v for k, v in _SAFE.items() if k != "HIREEX_DATABASE__URL"}
    assert _services(env) == [
        ("postgres", "HIREEX_DATABASE__URL (unset: code default)"),
    ]


@pytest.mark.parametrize(
    "url",
    [
        "redis://localhost:6379/0",
        "redis://127.0.0.1:6379",
        "redis://127.0.0.1",  # default port
        "redis://[::1]:6379/2",
        "rediss://user:secret@localhost:6379/0",
    ],
)
def test_host_redis_urls_are_refused(url: str) -> None:
    assert _services({**_SAFE, "REDIS_URL": url}) == [("redis", "REDIS_URL")]


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://user:pass@localhost:5432/hireex",
        "postgresql://postgres@127.0.0.1/postgres",  # default port
        "postgresql+asyncpg://u:p@[::1]:5432/x",
    ],
)
def test_host_postgres_urls_are_refused(url: str) -> None:
    assert _services({**_SAFE, "HIREEX_DATABASE__URL": url}) == [
        ("postgres", "HIREEX_DATABASE__URL"),
    ]


@pytest.mark.parametrize(
    ("name", "service"),
    [
        ("HIREEX_REDIS__URL", "redis"),
        ("HIREEX_DATABASE__MAINTENANCE_URL", "postgres"),
        ("HIREEX_TEST_DB_DSN", "postgres"),
        ("HIREEX_DB_ADMIN_URL", "postgres"),
    ],
)
def test_every_configured_url_is_checked(name: str, service: str) -> None:
    url = (
        "redis://localhost:6379/0"
        if service == "redis"
        else "postgresql://postgres:pw@localhost:5432/postgres"
    )
    assert _services({**_SAFE, name: url}) == [(service, name)]


def test_e2e_admin_host_and_port_are_checked() -> None:
    env = {**_SAFE, "HIREEX_DB_HOST": "localhost"}
    assert _services(env) == [("postgres", "HIREEX_DB_HOST/HIREEX_DB_PORT")]
    assert _services({**env, "HIREEX_DB_PORT": "55432"}) == []


@pytest.mark.parametrize(
    "url",
    [
        "redis://redis:6379/0",  # compose network host
        "redis://127.0.0.1:56379/0",
        "redis://10.0.0.5:6379/0",
        "unix:///var/run/redis.sock",
    ],
)
def test_non_host_redis_urls_pass(url: str) -> None:
    assert _services({**_SAFE, "REDIS_URL": url}) == []


def test_opt_ins_allow_each_service_separately() -> None:
    env = {
        "REDIS_URL": "redis://localhost:6379/0",
        "HIREEX_DATABASE__URL": "postgresql+asyncpg://p:pw@localhost:5432/hireex_ci",
    }
    assert _services({**env, guard.ALLOW_HOST_REDIS_ENV: "1"}) == [
        ("postgres", "HIREEX_DATABASE__URL"),
    ]
    assert _services({**env, guard.ALLOW_HOST_POSTGRES_ENV: "1"}) == [
        ("redis", "REDIS_URL"),
    ]
    both = {
        **env,
        guard.ALLOW_HOST_REDIS_ENV: "1",
        guard.ALLOW_HOST_POSTGRES_ENV: "true",
    }
    assert _services(both) == []
    # Anything else is not an opt-in.
    assert len(_services({**env, guard.ALLOW_HOST_REDIS_ENV: "0"})) == 2


def test_refusal_message_names_sources_and_fixes_without_credentials() -> None:
    env = {
        "REDIS_URL": "redis://:hunter2@localhost:6379/0",
        "HIREEX_DATABASE__URL": "postgresql+asyncpg://u:s3cret@localhost:5432/x",
    }
    message = guard.refusal_message(guard.find_host_services(env))
    assert "REDIS_URL -> redis at localhost:6379" in message
    assert "HIREEX_DATABASE__URL -> postgres at localhost:5432" in message
    assert "docker run --rm -d -p 127.0.0.1:56379:6379 redis:7-alpine" in message
    assert guard.ALLOW_HOST_REDIS_ENV in message
    assert guard.ALLOW_HOST_POSTGRES_ENV in message
    assert "hunter2" not in message
    assert "s3cret" not in message


def test_code_defaults_match_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard's defaults are the ones the app falls back to."""
    from core.cache.redis_helper import RedisCache
    from core.config import DatabaseSettings

    monkeypatch.delenv("REDIS_URL", raising=False)
    assert RedisCache().redis_url == guard.REDIS_CODE_DEFAULT
    monkeypatch.delenv("HIREEX_DATABASE__URL", raising=False)
    _, postgres = guard.effective_urls({})
    assert postgres == [
        ("HIREEX_DATABASE__URL (unset: code default)", DatabaseSettings().url),
    ]
