"""Portable discovery of the two helper executables LLM features shell out to.

Both helpers must be found by name on ``PATH`` (or an absolute env override),
never by a developer-machine absolute path. Relative ``PATH`` entries are
ignored, so a working-directory binary can never be silently promoted to the
trusted executable. Nothing from a request can select either binary.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import ModuleType

import pytest

from app.routes import llm as llm_routes
from domain import llm as domain_llm
from domain.llm import (
    APPLE_LOCAL_BIN_ENV,
    APPLE_LOCAL_BIN_NAME,
    AppleLocalModelClient,
    ModelConfigurationError,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# Split literals so this file itself trips neither forbidden-content rule.
DEV_HOME = "/" + "Users/sasha/"
LINUX_HOME = "/" + "home/someuser/"


def _install_binary(directory: Path, name: str) -> Path:
    binary = directory / name
    binary.write_text("#!/usr/bin/env python3\nprint('{}')\n", encoding="utf-8")
    binary.chmod(0o755)
    return binary


def _path_with(directory: Path) -> str:
    return f"{directory}{os.pathsep}{os.environ.get('PATH', '')}"


def _empty_path() -> str:
    """A PATH with no executable candidates anywhere."""
    return os.path.defpath


@pytest.fixture
def _cwd_with_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Cwd holding one binary named by ``BIN_NAME`` inside each test."""

    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_source_has_no_developer_home_paths() -> None:
    for relative, forbidden in (
        ("app/routes/llm.py", DEV_HOME),
        ("domain/llm.py", DEV_HOME),
        ("app/routes/llm.py", LINUX_HOME),
        ("domain/llm.py", LINUX_HOME),
    ):
        source = (PROJECT_ROOT / relative).read_text(encoding="utf-8")
        assert forbidden not in source, relative
    assert domain_llm.APPLE_LOCAL_BIN_ROOT == (
        PROJECT_ROOT / "native" / "apple-foundation" / ".build"
    )
    assert not hasattr(llm_routes, "HARNESS_DEFAULT_BIN")


def test_harness_discovery_uses_path_when_no_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    binary = _install_binary(tmp_path, llm_routes.HARNESS_BIN_NAME)
    monkeypatch.delenv(llm_routes.HARNESS_BIN_ENV, raising=False)
    monkeypatch.setenv("PATH", _path_with(tmp_path))

    assert llm_routes._harness_path() == binary


def test_harness_env_override_wins_over_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    override = _install_binary(tmp_path, "custom-harness")
    _install_binary(tmp_path, llm_routes.HARNESS_BIN_NAME)
    monkeypatch.setenv(llm_routes.HARNESS_BIN_ENV, str(override))
    monkeypatch.setenv("PATH", _path_with(tmp_path))

    assert llm_routes._harness_path() == override


def test_harness_discovery_returns_none_when_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.delenv(llm_routes.HARNESS_BIN_ENV, raising=False)
    monkeypatch.setenv("PATH", _empty_path())

    assert llm_routes._harness_path() is None


def test_harness_relative_path_entry_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    _cwd_with_binary: Path,
) -> None:
    _install_binary(tmp_path, llm_routes.HARNESS_BIN_NAME)
    monkeypatch.delenv(llm_routes.HARNESS_BIN_ENV, raising=False)
    monkeypatch.setenv("PATH", ".")

    assert llm_routes._harness_path() is None


def test_harness_unavailable_answers_safe_503(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    monkeypatch.delenv(llm_routes.HARNESS_BIN_ENV, raising=False)
    monkeypatch.setenv("PATH", _empty_path())

    async def run() -> None:
        with pytest.raises(HTTPException) as excinfo:
            await llm_routes._run_harness_catalog(5)
        assert excinfo.value.status_code == 503
        assert excinfo.value.detail == "the free-model catalog tool is not installed"
        assert excinfo.value.headers == {"Cache-Control": "no-store"}

    import asyncio

    asyncio.run(run())


def test_apple_local_discovery_uses_path_when_no_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    binary = _install_binary(tmp_path, APPLE_LOCAL_BIN_NAME)
    monkeypatch.delenv(APPLE_LOCAL_BIN_ENV, raising=False)
    monkeypatch.setenv("PATH", _path_with(tmp_path))

    client = AppleLocalModelClient()

    assert client._binary == str(binary)


def test_apple_local_env_override_wins_over_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    override = _install_binary(tmp_path, "custom-apple-binary")
    _install_binary(tmp_path, APPLE_LOCAL_BIN_NAME)
    monkeypatch.setenv(APPLE_LOCAL_BIN_ENV, str(override))
    monkeypatch.setenv("PATH", _path_with(tmp_path))

    client = AppleLocalModelClient()

    assert client._binary == str(override)


def test_apple_local_missing_binary_is_a_safe_configuration_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(APPLE_LOCAL_BIN_ENV, raising=False)
    monkeypatch.setenv("PATH", _empty_path())

    with pytest.raises(ModelConfigurationError) as excinfo:
        AppleLocalModelClient()
    assert excinfo.value.args[0] in (
        "the Apple local model binary path must be absolute",
        "the Apple local model binary is missing",
    )


def test_apple_local_relative_path_entry_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    _cwd_with_binary: Path,
) -> None:
    _install_binary(tmp_path, APPLE_LOCAL_BIN_NAME)
    monkeypatch.delenv(APPLE_LOCAL_BIN_ENV, raising=False)
    monkeypatch.setenv("PATH", ".")

    with pytest.raises(ModelConfigurationError) as excinfo:
        AppleLocalModelClient()
    assert excinfo.value.args[0] in (
        "the Apple local model binary path must be absolute",
        "the Apple local model binary is missing",
    )


def test_apple_local_override_may_be_a_path_to_install(tmp_path: Path) -> None:
    binary = _install_binary(tmp_path, APPLE_LOCAL_BIN_NAME)

    client = AppleLocalModelClient(binary)

    assert client._binary == str(binary)


def _module_file(module: ModuleType) -> Path:
    return Path(module.__file__ or "")


def test_llm_modules_compile(tmp_path: Path) -> None:
    import py_compile

    for module in (llm_routes, domain_llm):
        source = _module_file(module)
        assert source.is_file()
        py_compile.compile(str(source), doraise=True)
