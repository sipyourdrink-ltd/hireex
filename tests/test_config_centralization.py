"""
Tests for centralized configuration system.

Ensures proper precedence: secrets from .env, non-secrets from settings.toml,
with appropriate warnings for env overrides of non-secret settings.
"""

import logging
import os
from pathlib import Path
import tomllib
from unittest.mock import patch

import pytest

import core.config as config_mod
from core.config import (
    _clear_user_caches,
    get_settings,
)

# Expected non-secret values come from the shipped settings.toml, so the
# tests check precedence rather than one deployment's model choice.
_TOML = tomllib.loads(
    (Path(__file__).resolve().parents[1] / "config" / "settings.toml").read_text(
        encoding="utf-8",
    ),
)
_LLM = _TOML["llm"]
_SCORING = _TOML["scoring"]


class TestConfigCentralization:
    """Test configuration centralization and precedence."""

    def setup_method(self) -> None:
        """Reset warning flags before each test."""
        config_mod._warned_env_overrides = False

        # Clear the lru_cache to ensure fresh settings
        _clear_user_caches()

    def test_settings_toml_precedence_for_non_secrets(self) -> None:
        """Test that settings.toml values are used for non-secret settings."""
        settings = get_settings()

        # These should come from settings.toml, not env vars
        assert settings.llm.model == _LLM["model"]
        assert settings.llm.base_url == _LLM["base_url"]
        assert settings.llm.temperature == _LLM["temperature"]
        assert settings.llm.max_tokens == _LLM["max_tokens"]
        assert settings.scoring.batch_size == _SCORING["batch_size"]
        assert settings.scoring.concurrent_requests == _SCORING["concurrent_requests"]

    @patch.dict(os.environ, {"HIREEX_LLM__API_KEY": "env-secret"}, clear=False)
    def test_env_precedence_for_secrets(self) -> None:
        """Test that environment values are used for secrets."""
        _clear_user_caches()
        settings = get_settings()

        # These should come from the environment
        assert settings.llm.api_key == "env-secret"
        assert settings.database.url.startswith("postgresql+asyncpg://")

    def test_concurrent_requests_configuration(self) -> None:
        """Test that concurrent_requests is properly configured."""
        settings = get_settings()
        assert settings.scoring.concurrent_requests == _SCORING["concurrent_requests"]

    @patch.dict(
        os.environ,
        {
            "HIREEX_SCORING__BATCH_SIZE": "999",
            "HIREEX_LLM__MODEL": "some-other-model",
        },
    )
    def test_env_overrides_ignored_with_warning(self, caplog) -> None:
        """Test that non-secret env overrides are ignored and warnings are logged."""
        with caplog.at_level(logging.WARNING):
            _clear_user_caches()
            settings = get_settings()

        # Values should still come from settings.toml, not env
        assert settings.scoring.batch_size == _SCORING["batch_size"]  # not 999
        assert settings.llm.model == _LLM["model"]  # not some-other-model

        # Should have logged a warning
        warning_messages = [
            record.message for record in caplog.records if record.levelname == "WARNING"
        ]
        assert any(
            "Env overrides for non-secret settings detected" in msg
            for msg in warning_messages
        )

    @patch.dict(os.environ, {"OPENAI_API_KEY": "fallback-key"}, clear=False)
    @patch.dict(os.environ, {"HIREEX_LLM__API_KEY": ""}, clear=False)
    @patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}, clear=False)
    def test_openai_api_key_fallback(self, caplog) -> None:
        """Test OPENAI_API_KEY fallback when HIREEX_LLM__API_KEY is not set."""
        with caplog.at_level(logging.WARNING):
            _clear_user_caches()
            settings = get_settings()

        # Should use fallback key, and seed the empty OpenRouter key from it
        assert settings.llm.api_key == "fallback-key"
        assert settings.openrouter.api_key == "fallback-key"

        # Should have logged a warning about the fallback
        warning_messages = [
            record.message for record in caplog.records if record.levelname == "WARNING"
        ]
        assert any(
            "OPENROUTER_API_KEY is empty; falling back" in msg
            for msg in warning_messages
        )

    def test_provider_routing_configuration(self) -> None:
        """Test that provider routing is properly configured."""
        settings = get_settings()

        # Should have provider routing from settings.toml
        assert settings.llm.provider is not None
        assert "order" in settings.llm.provider
        assert "chutes" in settings.llm.provider["order"]

    def test_database_settings_from_toml(self) -> None:
        """Test that database non-secret settings come from TOML."""
        settings = get_settings()

        # Non-secret database settings from TOML
        assert settings.database.pool_size == 5
        assert settings.database.max_overflow == 10
        assert settings.database.echo is False

        # Secret database URL from env
        assert settings.database.url.startswith("postgresql+asyncpg://")

    def test_scoring_settings_alignment(self) -> None:
        """Test that scoring settings are properly configured."""
        settings = get_settings()

        # All from settings.toml
        assert settings.scoring.batch_size == _SCORING["batch_size"]
        assert settings.scoring.concurrent_requests == _SCORING["concurrent_requests"]
        assert settings.scoring.timeout == _SCORING["timeout"]
        assert (
            settings.scoring.min_description_length
            == _SCORING["min_description_length"]
        )

    @patch("core.config._load_toml")
    def test_missing_toml_file_handling(self, mock_load_toml) -> None:
        """Test graceful handling when settings.toml is missing."""
        mock_load_toml.return_value = {}

        _clear_user_caches()
        settings = get_settings()

        # Should fall back to class defaults
        assert isinstance(settings.scoring.batch_size, int)
        assert isinstance(settings.llm.temperature, float)

    def test_base_url_normalization(self) -> None:
        """Test that base_url is properly normalized with /v1 suffix."""
        settings = get_settings()

        # Should end with /v1
        assert settings.llm.base_url.endswith("/v1")
        assert "openrouter.ai" in settings.llm.base_url


class TestConfigValidation:
    """Test configuration validation and error handling."""

    def test_quick_validation_command(self) -> None:
        """Test the quick validation command from the requirements."""
        settings = get_settings()

        # This mimics the post-change test command
        result = {
            "batch_size": settings.scoring.batch_size,
            "concurrent": settings.scoring.concurrent_requests,
            "llm_model": settings.llm.model,
            "base_url": settings.llm.base_url,
        }

        # Validate expected values (all from settings.toml)
        assert result["batch_size"] == _SCORING["batch_size"]
        assert result["concurrent"] == _SCORING["concurrent_requests"]
        assert result["llm_model"] == _LLM["model"]
        assert result["base_url"] == _LLM["base_url"]

    @patch.dict(os.environ, {"HIREEX_LLM__API_KEY": "env-secret"}, clear=False)
    def test_no_functional_regressions(self) -> None:
        """Test that core functionality still works after config changes."""
        _clear_user_caches()
        settings = get_settings()

        # Test that all required settings are present and valid
        assert settings.llm.api_key is not None
        assert settings.database.url is not None
        assert settings.scoring.concurrent_requests > 0
        assert settings.scoring.batch_size > 0
        assert settings.llm.temperature >= 0.0
        assert settings.llm.max_tokens > 0

    @patch.dict(
        os.environ,
        {
            "HIREEX_SCORING__BATCH_SIZE": "10",
            "HIREEX_SCORING__CONCURRENT_REQUESTS": "5",
            "HIREEX_LLM__MODEL": "env-model",
            "HIREEX_LLM__BASE_URL": "https://env-url.com",
            "HIREEX_LLM__TEMPERATURE": "0.9",
            "HIREEX_LLM__MAX_TOKENS": "999999",
        },
    )
    def test_comprehensive_env_override_blocking(self, caplog) -> None:
        """Test that all non-secret env overrides are properly blocked."""
        with caplog.at_level(logging.WARNING):
            _clear_user_caches()
            settings = get_settings()

        # All values should come from settings.toml, ignoring env overrides
        assert settings.scoring.batch_size == _SCORING["batch_size"]  # not 10
        assert (
            settings.scoring.concurrent_requests == _SCORING["concurrent_requests"]
        )  # not 5
        assert settings.llm.model == _LLM["model"]  # not env-model
        assert settings.llm.base_url == _LLM["base_url"]  # not env-url
        assert settings.llm.temperature == _LLM["temperature"]  # not 0.9
        assert settings.llm.max_tokens == _LLM["max_tokens"]  # not 999999

        # Should have logged warning about ignored overrides
        warning_messages = [
            record.message for record in caplog.records if record.levelname == "WARNING"
        ]
        assert any(
            "Env overrides for non-secret settings detected" in msg
            for msg in warning_messages
        )


class TestConfigIntegration:
    """Integration tests for configuration system."""

    def test_scoring_flow_compatibility(self) -> None:
        """Test that scoring flow can use the configuration without issues."""
        settings = get_settings()

        # Test that scoring settings are compatible with expected usage
        assert hasattr(settings.scoring, "batch_size")
        assert hasattr(settings.scoring, "concurrent_requests")
        assert hasattr(settings.scoring, "timeout")

        # Test that LLM settings are compatible
        assert hasattr(settings.llm, "model")
        assert hasattr(settings.llm, "base_url")
        assert hasattr(settings.llm, "api_key")
        assert hasattr(settings.llm, "temperature")
        assert hasattr(settings.llm, "max_tokens")

    def test_search_flow_compatibility(self) -> None:
        """Test that search flow can use the configuration without issues."""
        settings = get_settings()

        # Test that database settings are available
        assert hasattr(settings.database, "url")
        assert hasattr(settings.database, "pool_size")
        assert hasattr(settings.database, "max_overflow")

        # Test that ingestion settings are available
        assert hasattr(settings.ingestion, "batch_size")
        assert not hasattr(settings.ingestion, "linkedin_username")
        assert not hasattr(settings.ingestion, "linkedin_password")

    def test_no_duplicate_configuration_sources(self) -> None:
        """Test that there are no conflicting configuration sources."""
        settings = get_settings()

        # Verify that settings are consistent and not conflicting
        # This would catch issues where env and TOML have different values
        # and the precedence isn't working correctly

        # For non-secrets, values should match what's in settings.toml
        expected_non_secret_values = {
            "llm.model": _LLM["model"],
            "llm.temperature": _LLM["temperature"],
            "llm.max_tokens": _LLM["max_tokens"],
            "scoring.batch_size": _SCORING["batch_size"],
            "scoring.concurrent_requests": _SCORING["concurrent_requests"],
            "database.pool_size": _TOML["database"]["pool_size"],
            "database.max_overflow": _TOML["database"]["max_overflow"],
        }

        for path, expected_value in expected_non_secret_values.items():
            parts = path.split(".")
            actual_value = getattr(getattr(settings, parts[0]), parts[1])
            assert actual_value == expected_value, (
                f"{path}: expected {expected_value}, got {actual_value}"
            )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
