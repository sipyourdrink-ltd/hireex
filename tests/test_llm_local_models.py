"""Ollama advice shares the current settings/MCP contract.

The old subprocess allowlist and {model, confirm} HTTP contract are superseded
by main's endpoint-aware {base_url, model, consent} flow. Its download and
no-save regressions are in test_llm_local_options.py; these checks cover the
remaining read-only compatibility helpers.
"""

from domain import local_models


def test_mcp_advice_uses_the_same_memory_and_choices(monkeypatch):
    monkeypatch.setattr(local_models, "server_memory_gb", lambda: 7.7)
    hardware = local_models._hardware()
    advice = local_models._recommendation()
    assert hardware["memory_gb"] == 7.7
    assert advice["model"] == local_models.recommended_model(7.7)
    assert advice["model"] in {item.id for item in local_models.LOCAL_MODEL_PRESETS}
    assert advice["requires_confirmation"] is True
    assert advice["requires_pull"] is True


def test_installed_choices_do_not_mutate_presets():
    model = local_models.LOCAL_MODEL_PRESETS[0].id
    installed = local_models.model_choices({model: 42, "custom:cv": 123})
    assert next(item for item in installed if item.id == model).installed
    assert next(item for item in installed if item.id == "custom:cv").installed
    assert not local_models.LOCAL_MODEL_PRESETS[0].installed
    assert not any(item.installed for item in local_models.model_choices({}))
