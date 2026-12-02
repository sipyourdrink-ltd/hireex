"""MT-17: typed-Settings migrations of formerly-bare ``os.getenv`` reads.

Each test exercises one of the seven call sites the ticket calls out:

* ``HIREEX_BENCH_DB_URL`` — was ``scripts/bench_stats_aggregate.py:_resolve_dsn``.
* ``LOCAL_DB_{HOST,PORT,USER,PASSWORD,NAME}`` — was ``scripts/local_db_ops.py``.
* ``OPENAI_API_KEY`` — was ``core/config.py:_post_load_validation`` +
  ``core/semantic/embedder.py:OpenAIEmbedder``.

The test contract is "the migrated field reads its env var correctly when
set, and falls back to the documented default when unset." We deliberately
do NOT assert the ``Settings`` constructor is side-effect-free against the
operator's actual ``.env``: pytest's ``monkeypatch`` neuters the env
namespace under test, but other settings keep loading from the real
environment so we don't recreate the whole bootstrap here.
"""

from __future__ import annotations

import importlib

import pytest

from core.config import BenchSettings, LLMSettings, LocalDbSettings

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_BENCH_VARS = ("HIREEX_BENCH_DB_URL",)
_LOCAL_DB_VARS = (
    "LOCAL_DB_HOST",
    "LOCAL_DB_PORT",
    "LOCAL_DB_USER",
    "LOCAL_DB_PASSWORD",
    "LOCAL_DB_NAME",
)
_OPENAI_VARS = ("OPENAI_API_KEY", "HIREEX_LLM__OPENAI_API_KEY")


def _purge(monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...]) -> None:
    """Delete every name in ``names`` from the env so defaults take over."""
    for n in names:
        monkeypatch.delenv(n, raising=False)


# ---------------------------------------------------------------------------
# Bench DSN
# ---------------------------------------------------------------------------


class TestBenchSettings:
    def test_default_is_empty_string(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _purge(monkeypatch, _BENCH_VARS)
        assert BenchSettings().db_url == ""

    def test_reads_env_var(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(
            "HIREEX_BENCH_DB_URL",
            "postgresql+asyncpg://u:p@h:5432/hireex_bench",
        )
        assert BenchSettings().db_url == (
            "postgresql+asyncpg://u:p@h:5432/hireex_bench"
        )

    def test_bench_script_resolver_uses_typed_field(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The migrated ``_resolve_dsn`` MUST read via ``BenchSettings``."""
        monkeypatch.setenv(
            "HIREEX_BENCH_DB_URL",
            "postgresql+asyncpg://from-env/db_bench",
        )
        # Import lazily so monkeypatch is in effect when the resolver runs.
        bench = importlib.import_module("scripts.bench_stats_aggregate")
        assert bench._resolve_dsn() == ("postgresql+asyncpg://from-env/db_bench")

    def test_bench_script_resolver_default(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _purge(monkeypatch, _BENCH_VARS)
        bench = importlib.import_module("scripts.bench_stats_aggregate")
        # Default is the docker-compose dev DSN; assert the suffix that
        # marks it as a disposable bench DB so the safety rail trips.
        assert bench._resolve_dsn().endswith("/hireex_bench")


# ---------------------------------------------------------------------------
# Local-DB tooling overrides
# ---------------------------------------------------------------------------


class TestLocalDbSettings:
    def test_defaults_are_all_none(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _purge(monkeypatch, _LOCAL_DB_VARS)
        ldb = LocalDbSettings()
        assert ldb.host is None
        assert ldb.port is None
        assert ldb.user is None
        assert ldb.password is None
        assert ldb.name is None

    def test_reads_all_five_env_vars(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        for k, v in {
            "LOCAL_DB_HOST": "10.0.0.1",
            "LOCAL_DB_PORT": "5433",
            "LOCAL_DB_USER": "alice",
            "LOCAL_DB_PASSWORD": "s3cret",
            "LOCAL_DB_NAME": "hireex_local",
        }.items():
            monkeypatch.setenv(k, v)
        ldb = LocalDbSettings()
        assert ldb.host == "10.0.0.1"
        assert ldb.port == "5433"
        assert ldb.user == "alice"
        assert ldb.password == "s3cret"
        assert ldb.name == "hireex_local"

    def test_local_db_ops_uses_typed_overrides(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        for k, v in {
            "LOCAL_DB_HOST": "10.0.0.1",
            "LOCAL_DB_PORT": "5433",
            "LOCAL_DB_USER": "alice",
            "LOCAL_DB_PASSWORD": "s3cret",
            "LOCAL_DB_NAME": "hireex_local",
        }.items():
            monkeypatch.setenv(k, v)
        # Ensure we don't accidentally short-circuit via the DSN parser.
        monkeypatch.delenv("HIREEX_DATABASE__URL", raising=False)
        local_db_ops = importlib.import_module("scripts.local_db_ops")
        params = local_db_ops._get_local_params()
        assert params == {
            "host": "10.0.0.1",
            "port": 5433,
            "user": "alice",
            "password": "s3cret",
            "db": "hireex_local",
        }


# ---------------------------------------------------------------------------
# OpenAI key
# ---------------------------------------------------------------------------


class TestOpenAIKey:
    def test_default_is_none(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _purge(monkeypatch, _OPENAI_VARS)
        assert LLMSettings().openai_api_key is None

    def test_reads_bare_openai_api_key(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _purge(monkeypatch, _OPENAI_VARS)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-from-bare")
        assert LLMSettings().openai_api_key == "sk-from-bare"

    def test_prefixed_form_also_works(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _purge(monkeypatch, _OPENAI_VARS)
        monkeypatch.setenv(
            "HIREEX_LLM__OPENAI_API_KEY",
            "sk-from-prefixed",
        )
        assert LLMSettings().openai_api_key == "sk-from-prefixed"

    def test_post_load_seeds_llm_api_key_from_openai_fallback(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``_post_load_validation`` must use the typed field, not getenv."""
        _purge(monkeypatch, _OPENAI_VARS)
        monkeypatch.delenv("HIREEX_LLM__API_KEY", raising=False)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-fallback")

        from core.config import Settings, _post_load_validation

        settings = Settings()
        # Smoke: pydantic-settings should already have wired the key on
        # the LLM submodel via the AliasChoices.
        assert settings.llm.openai_api_key == "sk-fallback"

        # And the post-load shim should mirror it onto ``llm.api_key``
        # when the latter is unset.
        settings.llm.api_key = None
        _post_load_validation(settings)
        assert settings.llm.api_key == "sk-fallback"
