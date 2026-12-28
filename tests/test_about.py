"""The "About this installation" data: operator, source, licence and notices.

LICENSE sections 4, 9.8 and 12 require a service to say who runs it, under which
terms, where its source is and which providers and plugins it uses. These tests
build the real app without a database: the surface must answer signed out.
"""

from __future__ import annotations

import logging
from pathlib import Path

import httpx
import pytest

from app.config import Settings, load_settings
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
SECRET = "about-test-secret-" + "x" * 32
UPSTREAM = "https://github.com/sipyourdrink-ltd/hireex"


def _multi_user(tmp_path: Path, **extra: object) -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://db-user:db-password@db.internal:5432/hireex",
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("jobs.example.org",),
        jwt_secret=SECRET,
        data_dir=tmp_path / "private-data",
        **extra,
    )


async def _get(settings: Settings, path: str, host: str, tmp_path: Path) -> httpx.Response:
    app = create_app(settings, require_web=False, data_dir=settings.data_dir or tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=f"http://{host}"
    ) as client:
        return await client.get(path)


def test_operator_settings_load_from_the_environment() -> None:
    settings = load_settings(
        {
            "HIREEX_OPERATOR_NAME": "  Example Career Club  ",
            "HIREEX_OPERATOR_CONTACT": "help@example.org",
            "HIREEX_SOURCE_URL": "https://git.example.org/club/hireex",
            "HIREEX_PRIVACY_URL": "https://example.org/privacy",
        }
    )
    assert settings.operator_name == "Example Career Club"
    assert settings.operator_contact == "help@example.org"
    assert settings.source_url == "https://git.example.org/club/hireex"
    assert settings.privacy_url == "https://example.org/privacy"


def test_operator_settings_default_to_unset_and_blank_means_unset() -> None:
    for env in (
        {},
        {
            "HIREEX_OPERATOR_NAME": "",
            "HIREEX_OPERATOR_CONTACT": " ",
            "HIREEX_SOURCE_URL": "",
            "HIREEX_PRIVACY_URL": "",
        },
    ):
        settings = load_settings(env)
        assert settings.operator_name is None
        assert settings.operator_contact is None
        assert settings.source_url is None
        assert settings.privacy_url is None


@pytest.mark.parametrize(
    "key,value",
    [
        ("HIREEX_SOURCE_URL", "javascript:alert(1)"),
        ("HIREEX_SOURCE_URL", "https://user:token@git.example.org/x"),
        ("HIREEX_PRIVACY_URL", "example.org/privacy"),
        ("HIREEX_OPERATOR_NAME", "two\nlines"),
        ("HIREEX_OPERATOR_CONTACT", "x" * 201),
    ],
)
def test_operator_settings_reject_unsafe_values(key: str, value: str) -> None:
    with pytest.raises(ValueError, match=key) as error:
        load_settings({key: value})
    assert "token" not in str(error.value)


async def test_local_install_answers_without_an_operator(tmp_path: Path) -> None:
    response = await _get(Settings(data_dir=tmp_path), "/api/about", "localhost", tmp_path)
    assert response.status_code == 200
    body = response.json()
    assert body["multi_user"] is False
    assert body["operator"] is None
    assert body["operator_missing"] is False
    assert body["source_url"].startswith(UPSTREAM)
    assert body["source_url_configured"] is False
    assert body["license_name"] == "Hireex Job Seeker License 1.0"
    assert body["required_notices"] == [
        "Required Notice: Copyright (c) 2025-2026 Alex Chernysh (https://hireex.ai)"
    ]
    assert {"id": "greenhouse", "label": "Greenhouse"} in body["sources"]
    assert {"id": "own_key", "label": "Own key (OpenRouter)"} in body["providers"]
    assert body["mail_enabled"] is False


async def test_configured_multi_user_install_shows_its_operator(tmp_path: Path) -> None:
    settings = _multi_user(
        tmp_path,
        operator_name="Example Career Club",
        operator_contact="help@example.org",
        source_url="https://git.example.org/club/hireex",
    )
    response = await _get(settings, "/api/about", "jobs.example.org", tmp_path)
    assert response.status_code == 200
    body = response.json()
    assert body["operator"] == {"name": "Example Career Club", "contact": "help@example.org"}
    assert body["operator_missing"] is False
    assert body["source_url"] == "https://git.example.org/club/hireex"
    assert body["source_url_configured"] is True
    for private in (SECRET, "db-password", "db-user", "db.internal", "private-data", "redis"):
        assert private not in response.text


async def test_multi_user_install_without_operator_is_flagged_and_still_starts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        response = await _get(_multi_user(tmp_path), "/api/about", "jobs.example.org", tmp_path)
    assert response.json()["operator_missing"] is True
    assert "HIREEX_OPERATOR_NAME" in caplog.text
    assert "HIREEX_OPERATOR_CONTACT" in caplog.text


async def test_no_operator_warning_on_a_local_install(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        create_app(Settings(data_dir=tmp_path), require_web=False)
    assert "HIREEX_OPERATOR_NAME" not in caplog.text


@pytest.mark.parametrize(
    "path,filename",
    [("/api/about/license", "LICENSE"), ("/api/about/notices", "THIRD_PARTY_NOTICES.md")],
)
async def test_licence_texts_are_served_signed_out(
    tmp_path: Path, path: str, filename: str
) -> None:
    response = await _get(_multi_user(tmp_path), path, "jobs.example.org", tmp_path)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.text == (ROOT / filename).read_text(encoding="utf-8")


@pytest.mark.parametrize("path", ["compose.lite.yml", "deploy/demo.yml", "deploy/production.yml"])
def test_compose_files_pass_the_operator_settings_through(path: str) -> None:
    text = (ROOT / path).read_text(encoding="utf-8")
    for name in ("OPERATOR_NAME", "OPERATOR_CONTACT", "SOURCE_URL", "PRIVACY_URL"):
        assert f"HIREEX_{name}: ${{HIREEX_{name}:-}}" in text, (path, name)
