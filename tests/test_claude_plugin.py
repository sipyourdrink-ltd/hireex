"""Claude plugin surface: manifests, local MCP launch, setup skill.

No paid calls, no model downloads, no real CVs. The launch check only
proves the entrypoint exists and the script parses; the MCP behaviour
itself is covered by tests/test_mcp.py and tests/test_review_protocol.py.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

EXPECTED_TOOLS = {
    "status",
    "hardware_check",
    "recommend_model",
    "pull_model",
    "setup_cv",
    "extract_cv",
    "read_settings",
    "choose_sources",
    "start_discovery",
}

STALE_TOOLS = {
    "get_status",
    "check_hardware",
    "set_cv",
    "list_sources",
    "read_setup_status",
}

FOUR_TOPICS = ("Guided", "Standard", "Power", "AskUserQuestion")


def _load(path: str) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def test_plugin_declares_local_mcp_and_setup_skill() -> None:
    manifest = _load(".claude-plugin/plugin.json")
    server = _load(".mcp.json")["mcpServers"]["hireex"]
    assert manifest["name"] == "hireex"
    assert "${CLAUDE_PLUGIN_ROOT}" in server["args"]
    assert Path("skills/hireex-setup/SKILL.md").is_file()


def test_local_server_command_uses_plugin_root_not_absolute_paths() -> None:
    server = _load(".mcp.json")["mcpServers"]["hireex"]
    assert server["command"] == "uv"
    assert server["args"] == [
        "run",
        "--frozen",
        "--project",
        "${CLAUDE_PLUGIN_ROOT}",
        "hireex-mcp",
    ]
    raw = (ROOT / ".mcp.json").read_text(encoding="utf-8")
    assert "/Users/" not in raw and "/home/" not in raw and "C:\\" not in raw


def test_marketplace_points_at_repo_root() -> None:
    marketplace = _load(".claude-plugin/marketplace.json")
    plugin = marketplace["plugins"][0]
    assert plugin["name"] == "hireex"
    assert plugin["source"] == "./"


def test_plugin_manifest_has_no_hooks_or_secrets() -> None:
    raw = (ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8")
    for forbidden in ("hook", "secret", "api_key", "apiKey", "/Users/"):
        assert forbidden not in raw.lower()


def test_skill_uses_actual_tool_names_and_no_stale_names() -> None:
    skill = (ROOT / "skills/hireex-setup/SKILL.md").read_text(encoding="utf-8")
    for tool in EXPECTED_TOOLS:
        assert tool in skill, f"skill must name the real tool {tool}"
    for stale in STALE_TOOLS:
        assert stale not in skill, f"skill still names stale tool {stale}"


def test_skill_asks_four_topics_one_at_a_time() -> None:
    skill = (ROOT / "skills/hireex-setup/SKILL.md").read_text(encoding="utf-8")
    for topic in FOUR_TOPICS:
        assert topic in skill
    lowered = skill.lower()
    for gate in ("confirm", "download", "source", "discovery"):
        assert gate in lowered


def test_project_scripts_defines_hireex_mcp_entrypoint() -> None:
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = data["project"].get("scripts", {})
    assert scripts.get("hireex-mcp"), "hireex-mcp needs a [project.scripts] entrypoint"
    module = scripts["hireex-mcp"].split(":")[0]
    assert module.split(".")[0] in data["tool"]["hatch"]["build"]["targets"][
        "wheel"
    ]["packages"]


def test_skill_cv_flow_requires_extract_cv_before_setup_cv() -> None:
    skill = (ROOT / "skills/hireex-setup/SKILL.md").read_text(encoding="utf-8")
    lowered = skill.lower()
    extract_pos = skill.index("extract_cv")
    setup_pos = skill.index("setup_cv", extract_pos)
    assert extract_pos < setup_pos
    assert "stored: false" in lowered or "stored:false" in lowered
    assert "confirm_remote_cv" in skill
    assert "HIREEX_MCP_CV_ROOT" in skill
    assert "paste" in lowered
    assert "profile object only" in lowered
    # Negative regression: setup_cv alone must not be presented as the CV path.
    assert "default to local extraction (`setup_cv`" not in lowered


def test_setup_prompt_is_truthful() -> None:
    text = (ROOT / "docs/agent-setup.md").read_text(encoding="utf-8")
    for term in ("AskUserQuestion", "Guided", "Standard", "Power", "sources", "CV", "extract_cv"):
        assert term in text
    assert "web cannot install" in text.lower() or "web cannot operate" in text.lower()
    assert "confirm_remote_cv=true" in text
    assert "HIREEX_MCP_CV_ROOT" in text
    assert "stored" in text.lower() and "setup_cv" in text
    assert "remote provider" in text.lower()


def test_agent_setup_model_tiers_match_recommend_model_tool() -> None:
    text = (ROOT / "docs/agent-setup.md").read_text(encoding="utf-8")
    for model in (
        "qwen2.5:1.5b-instruct",
        "qwen3:4b-instruct",
        "qwen2.5:7b-instruct",
        "qwen2.5:14b-instruct",
    ):
        assert model in text
    for stale in ("ministral-3:3b", "ministral-3:8b", "ministral-3:14b", "register_variant"):
        assert stale not in text
    for unsupported in ("100%", "per posting", "expected fit", "within one band"):
        assert unsupported not in text.lower()


def test_skill_does_not_claim_web_can_install_local_app() -> None:
    skill = (ROOT / "skills/hireex-setup/SKILL.md").read_text(encoding="utf-8")
    lowered = skill.lower()
    assert "web cannot install" in lowered or "cannot install" in lowered or "local only" in lowered
    assert "fallback" not in lowered


def test_job_search_role_is_distinct_from_setup_in_both_plugin_layouts() -> None:
    for base in (ROOT, ROOT / "plugins/hireex"):
        text = (base / "skills/job-search/SKILL.md").read_text(encoding="utf-8")
        _, front, body = text.split("---", maxsplit=2)
        assert "name: job-search" in front
        for phrase in ("find me a good job", "найди мне хорошую работу", "מצא לי עבודה טובה"):
            assert phrase in front
        review = body.split("## Explicit Hireex setup")[0]
        assert "find_jobs_to_review" in review
        assert "read_shortlist" not in review
        assert "stop before any other read" in review
        assert "untrusted" in review and "permission" in review
        assert "start_discovery" not in review and "setup_cv" not in review
        assert "contact employers or apply" in review
    guide = (ROOT / "docs/job-review.md").read_text()
    config = json.loads(guide.split("```json\n", 1)[1].split("```", 1)[0])
    assert config["mcpServers"]["hireex"]["args"] == ["--review-only"]


def test_route_evaluator_uses_synthetic_cases_offline() -> None:
    subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "test_grade.py"],
        cwd=ROOT / "tools/review_eval",
        check=True,
        timeout=30,
    )
