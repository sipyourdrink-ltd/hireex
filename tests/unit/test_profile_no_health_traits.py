"""Profiles never carry psychological or health traits.

The ``PsychTraits`` section and ``personality.stress_tolerance`` are gone
from the schema. Older profiles that still contain them are cleaned when
loaded, so the fields are neither stored back nor sent to an LLM; the
only plain fact in the old section (spoken languages) moves to the
top-level ``languages`` field.

The raw-text paths are covered too (review B1): ``POST /profile`` never
stores a trait section, ``GET /profile`` never returns one, and
``POST /settings/generate/{key}`` never sends one to the model, even
from a legacy file. All of them go through
:mod:`core.profile.traits`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
import tomllib
from typing import Any

import httpx
import pytest

from api.dependencies import get_db
from api.main import app
from api.routes import (
    auto_profile as auto_profile_route,
    profile as profile_route,
    settings as settings_route,
)
from core.agents.boot_schemas import BootInputs
from core.config import CandidateProfile as RuntimeProfile
from core.profile.io import dumps, load_profile
from core.profile.schema import CandidateProfile, Personality
from core.profile.traits import (
    sanitize_profile_toml,
    strip_excluded_profile_traits,
)

_LEGACY = {
    "psych_traits": {
        "adhd": True,
        "stress_sensitivity": True,
        "overwhelmed_by": ["open-plan offices"],
        "triggers": ["live coding"],
        "languages": [{"name": "English", "level": "Fluent"}],
    },
    "personality": {"stress_tolerance": "low", "prefers_async_thinking": True},
}
_FORBIDDEN = (
    "psych_traits",
    "adhd",
    "stress_sensitivity",
    "stress_tolerance",
    "overwhelmed_by",
    "triggers",
)


def test_schema_has_no_health_trait_fields() -> None:
    assert "psych_traits" not in CandidateProfile.model_fields
    assert "stress_tolerance" not in Personality.model_fields
    assert "languages" in CandidateProfile.model_fields


def test_legacy_traits_are_dropped_on_load() -> None:
    dumped = CandidateProfile.model_validate(_LEGACY).model_dump_json()
    for name in _FORBIDDEN:
        assert name not in dumped, name
    profile = CandidateProfile.model_validate(_LEGACY)
    assert [lang.name for lang in profile.languages] == ["English"]
    assert profile.personality.prefers_async_thinking is True


def test_runtime_profile_sent_to_llm_has_no_traits() -> None:
    """The scorer serialises ``core.config.CandidateProfile`` into the prompt."""
    dumped = RuntimeProfile(**_LEGACY).model_dump_json()
    for name in _FORBIDDEN:
        assert name not in dumped, name


def test_extraction_prompt_does_not_ask_for_traits() -> None:
    prompt = (
        Path(__file__).resolve().parents[2] / "prompts" / "extract_profile.md"
    ).read_text(encoding="utf-8")
    for name in _FORBIDDEN:
        assert name not in prompt, name


# --------------------------------------------------------------------------- #
# Shared sanitiser (core.profile.traits) and the loaders that use it.
# --------------------------------------------------------------------------- #

_LEGACY_TOML = """\
# kept comment
adhd = true

[candidateProfile]
name = "Sample Candidate"
target_roles = ["Backend Engineer"]

[psych_traits]
adhd = true
stress_sensitivity = true
overwhelmed_by = ["open-plan offices"]
triggers = ["live coding"]
languages = [{ name = "English", level = "Fluent" }]

[personality]
stress_tolerance = "low"
prefers_async_thinking = true
triggers = ["noise"]
"""


def _assert_clean(text: str) -> None:
    for name in _FORBIDDEN:
        assert name not in text, name


def test_shared_sanitiser_strips_sections_and_nested_keys() -> None:
    cleaned = strip_excluded_profile_traits(tomllib.loads(_LEGACY_TOML))
    _assert_clean(repr(cleaned))
    assert cleaned["candidateProfile"]["name"] == "Sample Candidate"
    assert cleaned["personality"] == {"prefers_async_thinking": True}
    assert cleaned["languages"] == [{"name": "English", "level": "Fluent"}]


def test_sanitize_profile_toml_keeps_clean_text_byte_for_byte() -> None:
    clean = '# my note\n[candidateProfile]\nname = "x"\n'
    assert sanitize_profile_toml(clean) == clean
    # For model input the text is always re-serialised (no comments).
    assert "# my note" not in sanitize_profile_toml(clean, preserve_layout=False)
    with pytest.raises(tomllib.TOMLDecodeError):
        sanitize_profile_toml("[unterminated")


def test_shared_loader_strips_legacy_file(tmp_path: Path) -> None:
    path = tmp_path / "candidate_profile.toml"
    path.write_text(_LEGACY_TOML, encoding="utf-8")
    profile = load_profile(path)
    _assert_clean(profile.model_dump_json())
    assert [lang.name for lang in profile.languages] == ["English"]


def test_typed_dump_strips_traits_that_skipped_validation() -> None:
    profile = CandidateProfile.model_construct(adhd=True, triggers=["x"])
    _assert_clean(dumps(profile, "toml"))
    _assert_clean(dumps(profile, "json"))


def test_runtime_profile_strips_nested_trait_keys() -> None:
    dumped = RuntimeProfile(**tomllib.loads(_LEGACY_TOML)).model_dump_json()
    _assert_clean(dumped)


def test_agent_boot_inputs_strip_traits() -> None:
    inputs = BootInputs(profile=tomllib.loads(_LEGACY_TOML), search_queries={})
    _assert_clean(repr(inputs.profile))
    assert inputs.profile["candidateProfile"]["target_roles"] == ["Backend Engineer"]


def test_auto_profile_backup_strips_traits(tmp_path: Path) -> None:
    target = tmp_path / "users" / "u1" / "config" / "candidate_profile.toml"
    target.parent.mkdir(parents=True)
    target.write_text(_LEGACY_TOML, encoding="utf-8")
    _, backup = auto_profile_route._write_profile_atomic(
        target, '[candidateProfile]\nname = "new"\n'
    )
    assert backup is not None
    backup_text = Path(backup).read_text(encoding="utf-8")
    _assert_clean(backup_text)
    assert "Sample Candidate" in backup_text


def test_migration_script_copy_strips_traits(tmp_path: Path) -> None:
    import migrate_global_to_user_configs as migrate

    src = tmp_path / "candidate_profile.toml"
    src.write_text(_LEGACY_TOML, encoding="utf-8")
    dst = tmp_path / "profiles" / "user.toml"
    assert (
        migrate._migrate_one(src=src, dst=dst, surface="profile", dry_run=False)
        == "copy"
    )
    _assert_clean(dst.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# Raw routes: POST/GET /profile and POST /settings/generate/{key}.
# --------------------------------------------------------------------------- #


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def no_db() -> Iterator[None]:
    """The routes under test never need a database session."""

    async def _none() -> AsyncIterator[None]:
        yield None

    app.dependency_overrides[get_db] = _none
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def profile_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "candidate_profile.toml"
    monkeypatch.setattr(profile_route, "_user_profile_path", lambda _uid: target)
    monkeypatch.setattr(profile_route, "_LEGACY_GLOBAL_PROFILE_PATH", target)
    monkeypatch.setattr(settings_route, "_resolve_profile_path", lambda _uid: target)
    return target


class _CapturingBackend:
    """Stand-in for ``OpenRouterBackend``: records the prompt, never calls out."""

    prompts: list[str] = []
    built = 0

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        type(self).built += 1

    async def complete_text_chain(
        self, *, prompt: str, **_kwargs: Any
    ) -> tuple[str, str, int]:
        type(self).prompts.append(prompt)
        return ("draft = true\n", "stub/model", 1)

    async def aclose(self) -> None:
        return None


@pytest.fixture
def capturing_backend(monkeypatch: pytest.MonkeyPatch) -> type[_CapturingBackend]:
    _CapturingBackend.prompts = []
    _CapturingBackend.built = 0
    monkeypatch.setattr(settings_route, "OpenRouterBackend", _CapturingBackend)
    monkeypatch.setattr(
        settings_route, "get_settings_for_user", lambda _email: object()
    )
    return _CapturingBackend


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


async def test_post_profile_does_not_store_traits(profile_file: Path) -> None:
    async with _client() as c:
        r = await c.post("/profile", json={"content": _LEGACY_TOML})
    assert r.status_code == 200, r.text
    stored = _read(profile_file)
    _assert_clean(stored)
    assert r.json()["bytes"] == len(stored.encode("utf-8"))
    data = tomllib.loads(stored)
    assert data["candidateProfile"]["name"] == "Sample Candidate"
    assert data["personality"] == {"prefers_async_thinking": True}
    assert data["languages"] == [{"name": "English", "level": "Fluent"}]


async def test_get_profile_hides_legacy_traits(profile_file: Path) -> None:
    _write(profile_file, _LEGACY_TOML)
    async with _client() as c:
        r = await c.get("/profile")
    assert r.status_code == 200
    _assert_clean(r.text)
    assert "Sample Candidate" in r.text


async def test_generate_never_sends_traits_to_the_model(
    profile_file: Path,
    capturing_backend: type[_CapturingBackend],
    no_db: None,
) -> None:
    _write(profile_file, _LEGACY_TOML)
    async with _client() as c:
        r = await c.post("/settings/generate/search_queries")
    assert r.status_code == 200, r.text
    assert len(capturing_backend.prompts) == 1
    prompt = capturing_backend.prompts[0]
    _assert_clean(prompt)
    assert "Sample Candidate" in prompt


async def test_generate_refuses_unparseable_profile(
    profile_file: Path,
    capturing_backend: type[_CapturingBackend],
    no_db: None,
) -> None:
    _write(profile_file, "[psych_traits]\nadhd = true\n[broken")
    async with _client() as c:
        r = await c.post("/settings/generate/search_queries")
    assert r.status_code == 422
    assert capturing_backend.built == 0
    assert capturing_backend.prompts == []


async def test_post_then_generate_round_trip_has_no_traits(
    profile_file: Path,
    capturing_backend: type[_CapturingBackend],
    no_db: None,
) -> None:
    """The reviewer's probe: submit traits, then generate from the stored file."""
    async with _client() as c:
        assert (
            await c.post("/profile", json={"content": _LEGACY_TOML})
        ).status_code == 200
        assert (await c.post("/settings/generate/search_queries")).status_code == 200
    _assert_clean(_read(profile_file))
    _assert_clean(capturing_backend.prompts[0])
