"""Local setup MCP server (:mod:`core.agent_setup`): tools, refusals, hardware and tiers.

Offline. The Hireex API and Ollama are ``httpx.MockTransport`` fakes; the
hardware probe is a stub or parses canned command output. No model is
downloaded and no inference runs.
"""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import socket
from typing import Any

import httpx
from mcp import Client
import pytest

from core.agent_setup import hardware, server, tiers
from core.agent_setup.hardware import GPU, Hardware
from core.agent_setup.hireex_api import HireexAPI, local_api_url
from core.agent_setup.ollama import (
    HIREEX_NUM_CTX,
    NotLocalError,
    local_ollama_url,
    valid_model_name,
    variant_name,
)
from core.llm.local import BlockedAddressError, LocalModelError

SOURCES = ["greenhouse", "lever", "ashby", "remoteok"]
TIER_DATA = tiers.load_tiers()
DEFAULT = TIER_DATA["default_model"]
MEDIUM, LARGE = "ministral-3:8b", "ministral-3:14b"
TIER_MODEL = {"small": DEFAULT, "medium": MEDIUM, "large": LARGE}


# --------------------------------------------------------------------------- #
# fakes
# --------------------------------------------------------------------------- #


class FakeHireex:
    """In-memory lite API behind ``/api``."""

    def __init__(self, *, mode: str = "none", available: bool = False) -> None:
        self.mode = mode
        self.available = available
        self.model: str | None = None
        self.flags = dict.fromkeys(SOURCES, False)
        self.calls: list[tuple[str, str, Any]] = []
        self.committed: dict[str, Any] | None = None
        self.draft: dict[str, Any] = {
            "candidateProfile": {
                "identity": "Backend engineer",
                "total_years": 6,
                "target_roles": ["Backend Engineer"],
                "adhd": "should never be stored",
            },
            "core": {"tools": ["Python", "PostgreSQL"]},
            "psych_traits": {"stress_tolerance": "high"},
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert path.startswith("/api/"), path
        path = path[len("/api") :]
        body: Any = None
        if request.method in {"POST", "PUT"} and request.headers.get(
            "content-type", ""
        ).startswith("application/json"):
            body = json.loads(request.content)
        self.calls.append((request.method, path, body))
        enabled = [n for n, on in self.flags.items() if on]
        if (request.method, path) == ("GET", "/setup/status"):
            return httpx.Response(
                200,
                json={
                    "first_run": self.model is None,
                    "auth_mode": "local_single_user",
                    "llm": {"mode": self.mode, "configured": self.model is not None},
                    "sources_enabled": enabled,
                    "sources_available": SOURCES,
                    "steps": [],
                },
            )
        if (request.method, path) == ("GET", "/local-models/status"):
            return httpx.Response(
                200,
                json={
                    "mode": self.mode,
                    "base_url": None,
                    "model": self.model,
                    "available": self.available,
                    "message": "ready" if self.available else "Ollama is not running",
                },
            )
        if (request.method, path) == ("GET", "/procs/ingest"):
            return httpx.Response(200, json={"state": "idle"})
        if (request.method, path) == ("POST", "/procs/ingest/action"):
            return httpx.Response(200, json={"state": "running"})
        if (request.method, path) == ("PUT", "/settings/llm"):
            self.mode, self.model = "local", body["local"]["model"]
            return httpx.Response(
                200, json={"mode": "local", "local": {"model": self.model}}
            )
        if (request.method, path) == ("GET", "/settings"):
            return httpx.Response(
                200, json={"source_enabled": dict(self.flags), "keep": 1}
            )
        if (request.method, path) == ("POST", "/settings"):
            assert body["keep"] == 1
            self.flags = dict(body["source_enabled"])
            return httpx.Response(200, json=body)
        if (request.method, path) == ("POST", "/settings/auto_profile"):
            return httpx.Response(
                200, json={"draft_profile": self.draft, "warnings": []}
            )
        if (request.method, path) == ("POST", "/settings/commit_profile"):
            self.committed = body["profile"]
            return httpx.Response(200, json={"bytes_written": 10})
        return httpx.Response(404, json={"detail": "Not Found"})

    def paths(self) -> list[str]:
        return [f"{m} {p}" for m, p, _ in self.calls]


class FakeOllama:
    def __init__(self, installed: list[str] | None = None) -> None:
        self.installed = list(installed or [])
        self.calls: list[tuple[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.url.path, body))
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": n, "size": 1} for n in self.installed]}
            )
        if request.url.path == "/api/pull":
            lines = [
                {"status": "pulling manifest"},
                {"status": "downloading", "total": 100, "completed": 40},
                {"status": "downloading", "total": 100, "completed": 100},
                {"status": "success"},
            ]
            self.installed.append(body["model"])
            return httpx.Response(
                200, content="\n".join(json.dumps(x) for x in lines).encode()
            )
        if request.url.path == "/api/create":
            self.installed.append(body["model"])
            return httpx.Response(200, json={"status": "success"})
        return httpx.Response(404)

    def paths(self) -> list[str]:
        return [p for p, _ in self.calls]


def _hw(ram: float = 16, *, unified: bool = False, free: float = 100.0) -> Hardware:
    gpus = [GPU(name="Apple M-series", vram_gb=ram, kind="unified")] if unified else []
    return Hardware(
        os="Darwin",
        arch="arm64",
        cpu="Test CPU",
        ram_gb=ram,
        gpus=gpus,
        free_disk_gb=free,
    )


def _deps(
    api: FakeHireex | None = None,
    ollama: FakeOllama | None = None,
    *,
    hw: Hardware | None = None,
    ollama_url: str = "http://127.0.0.1:11434",
    api_down: bool = False,
) -> server.Deps:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    api_transport = httpx.MockTransport(
        down if api_down else (api or FakeHireex()).handler
    )
    return server.Deps(
        api=HireexAPI("http://127.0.0.1:8080/api", transport=api_transport),
        ollama_url=ollama_url,
        ollama_transport=httpx.MockTransport((ollama or FakeOllama()).handler),
        probe_hardware=lambda: hw or _hw(),
    )


async def _call(
    deps: server.Deps, tool: str, args: dict[str, Any] | None = None, **kw: Any
) -> Any:
    async with Client(server.build_server(deps)) as client:
        return await client.call_tool(tool, args or {}, **kw)


def _text(result: Any) -> str:
    return "\n".join(c.text for c in result.content)


# --------------------------------------------------------------------------- #
# server surface
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_lists_the_setup_tools() -> None:
    async with Client(server.build_server(_deps())) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names == {
        "get_status",
        "check_hardware",
        "recommend_model",
        "pull_model",
        "set_cv",
        "list_sources",
        "choose_sources",
        "start_discovery",
    }


def test_http_transport_binds_loopback_only(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        server.MCPServer,
        "run",
        lambda self, transport="stdio", **kw: seen.append((transport, kw)),
    )
    server.main(["--http", "--port", "9123"])
    server.main([])
    assert seen == [
        ("streamable-http", {"host": "127.0.0.1", "port": 9123}),
        ("stdio", {}),
    ]


# --------------------------------------------------------------------------- #
# get_status
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_status_reports_next_step() -> None:
    api = FakeHireex()
    result = await _call(_deps(api), "get_status")
    assert not result.is_error
    assert "not set up" in _text(result)
    assert result.structured_content["running"] is True
    assert "check_hardware" in result.structured_content["next_step"]


@pytest.mark.asyncio
async def test_status_when_hireex_is_not_running() -> None:
    result = await _call(_deps(api_down=True), "get_status")
    assert result.is_error
    assert "not running" in _text(result)
    assert result.structured_content == {
        "running": False,
        "api_url": "http://127.0.0.1:8080/api",
    }


# --------------------------------------------------------------------------- #
# hardware and model tiers
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_check_hardware_returns_text_and_data() -> None:
    result = await _call(_deps(hw=_hw(32, unified=True)), "check_hardware")
    assert "32 GB memory shared with the GPU" in _text(result)
    assert result.structured_content["hardware"]["ram_gb"] == 32
    assert result.structured_content["hardware"]["unified_memory"] is True


def test_detect_macos_apple_silicon() -> None:
    outputs = {
        "hw.memsize": str(32 * 1024**3),
        "machdep.cpu.brand_string": "Test Chip",
        "SPDisplaysDataType": json.dumps(
            {"SPDisplaysDataType": [{"sppci_model": "Apple GPU", "sppci_cores": "16"}]}
        ),
    }

    def run(argv: list[str]) -> str | None:
        return next((v for k, v in outputs.items() if k in argv), None)

    hw = hardware.detect(run, system="Darwin")
    assert hw.ram_gb == 32
    assert hw.cpu == "Test Chip"
    assert hw.unified_memory
    assert hw.gpus[0].vram_gb == 32


def test_detect_macos_discrete_vram() -> None:
    profiler = {
        "SPDisplaysDataType": [{"sppci_model": "Radeon Pro", "spdisplays_vram": "8 GB"}]
    }
    run: Callable[[list[str]], str | None] = lambda argv: (  # noqa: E731
        str(16 * 1024**3) if "hw.memsize" in argv else json.dumps(profiler)
    )
    hw = hardware.detect(run, system="Darwin")
    assert hw.max_vram_gb == 8
    assert not hw.unified_memory


def test_detect_linux_with_nvidia_and_rocm() -> None:
    files = {
        "/proc/meminfo": "MemTotal:       16303724 kB\n",
        "/proc/cpuinfo": "model name : Test CPU\n",
    }

    def run(argv: list[str]) -> str | None:
        if argv[0] == "nvidia-smi":
            return "NVIDIA Test 24G, 24564\n"
        if argv[0] == "rocm-smi":
            return json.dumps(
                {
                    "card0": {
                        "Card series": "AMD Test",
                        "VRAM Total Memory (B)": str(16 * 1024**3),
                    }
                }
            )
        return None

    hw = hardware.detect(run, system="Linux", read_file=files.get)
    assert hw.ram_gb == pytest.approx(15.5, abs=0.1)
    assert hw.cpu == "Test CPU"
    assert [g.name for g in hw.gpus] == ["NVIDIA Test 24G", "AMD Test"]
    assert hw.max_vram_gb == 24


def test_detect_survives_missing_probes() -> None:
    hw = hardware.detect(lambda argv: None, system="Linux", read_file=lambda p: None)
    assert hw.gpus == []
    assert hw.os == "Linux"


@pytest.mark.parametrize(
    ("memory", "tier"),
    [
        (4, "small"),
        (8, "small"),
        (15.5, "medium"),
        (16, "medium"),
        (24, "medium"),
        (32, "large"),
        (64, "large"),
    ],
)
def test_pick_tier_takes_the_strongest_that_fits(memory: float, tier: str) -> None:
    assert tiers.pick_tier(TIER_DATA["tiers"], memory)["id"] == tier


def test_usable_memory_rules() -> None:
    assert tiers.usable_memory(_hw(32, unified=True))[0] == 32
    big_gpu = Hardware(os="Linux", arch="x86_64", ram_gb=16, gpus=[GPU("G", 24)])
    assert tiers.usable_memory(big_gpu)[0] == 24
    small_gpu = Hardware(os="Linux", arch="x86_64", ram_gb=32, gpus=[GPU("G", 6)])
    memory, basis = tiers.usable_memory(small_gpu)
    assert memory == 32
    assert "CPU" in basis
    assert tiers.usable_memory(None, ram_gb=8)[0] == 8


@pytest.mark.parametrize(
    ("memory", "tier", "alternatives"),
    [
        (4, "small", []),
        (16, "medium", [MEDIUM]),
        (32, "large", [MEDIUM, LARGE]),
    ],
)
def test_recommend_defaults_to_the_small_model_on_every_tier(
    memory: float, tier: str, alternatives: list[str]
) -> None:
    rec = tiers.recommend(_hw(memory), installed={DEFAULT})
    assert rec["tier"] == tier
    assert rec["recommended"] == DEFAULT
    assert rec["default"]["installed"] is True
    assert [a["model"] for a in rec["alternatives"]] == alternatives
    assert all(a["fits"] for a in rec["alternatives"])
    assert rec["below_smallest_tier"] is (memory < 8)


def test_tiers_file_is_complete() -> None:
    assert TIER_DATA["default_model"] == DEFAULT == "ministral-3:3b"
    assert [t["id"] for t in TIER_DATA["tiers"]] == ["small", "medium", "large"]
    assert {t["default"] for t in TIER_DATA["tiers"]} == {DEFAULT}
    named = {m["model"] for m in TIER_DATA["models"]}
    assert {DEFAULT, MEDIUM, LARGE} == named
    for tier in TIER_DATA["tiers"]:
        assert set(tier["alternatives"]) <= named
    for entry in TIER_DATA["models"]:
        assert valid_model_name(entry["model"])
        assert entry["licence"] in {"Apache-2.0", "MIT"}
        assert {
            "valid_rate",
            "exact_band_agreement",
            "within_one_band_agreement",
            "median_latency_s",
        } <= set(entry["results"])


@pytest.mark.asyncio
async def test_recommend_model_offers_the_default_and_fitting_alternatives() -> None:
    ollama = FakeOllama(installed=[DEFAULT])
    result = await _call(
        _deps(ollama=ollama, hw=_hw(32, unified=True)), "recommend_model"
    )
    data = result.structured_content
    assert data["recommended"] == DEFAULT
    assert [a["model"] for a in data["alternatives"]] == [MEDIUM, LARGE]
    text = _text(result)
    assert f"Recommended: {DEFAULT}" in text
    assert "already installed" in text
    assert "best and fastest on the 20-posting test" in text
    assert f"Larger alternatives that fit this computer: {MEDIUM}" in text
    assert "confirm: true" in text


@pytest.mark.asyncio
async def test_recommend_model_uses_the_users_figures() -> None:
    result = await _call(_deps(hw=_hw(64)), "recommend_model", {"ram_gb": 8})
    assert result.structured_content["recommended"] == DEFAULT
    assert result.structured_content["tier"] == "small"
    assert result.structured_content["alternatives"] == []


# --------------------------------------------------------------------------- #
# pull_model
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_pull_without_confirm_downloads_nothing() -> None:
    ollama = FakeOllama()
    api = FakeHireex()
    result = await _call(
        _deps(api, ollama), "pull_model", {"model": TIER_MODEL["small"]}
    )
    assert result.is_error
    assert result.structured_content["reason"] == "confirmation_required"
    assert "/api/pull" not in ollama.paths()
    assert "/api/create" not in ollama.paths()
    assert api.calls == []


@pytest.mark.asyncio
async def test_pull_with_confirm_streams_progress_and_selects_the_model() -> None:
    ollama = FakeOllama()
    api = FakeHireex()
    progress: list[tuple[float, float | None, str | None]] = []

    async def on_progress(
        done: float, total: float | None, message: str | None
    ) -> None:
        progress.append((done, total, message))

    model = TIER_MODEL["medium"]
    result = await _call(
        _deps(api, ollama),
        "pull_model",
        {"model": model, "confirm": True},
        progress_callback=on_progress,
    )
    assert not result.is_error, _text(result)
    assert result.structured_content == {
        "ok": True,
        "model": model,
        "variant": None,
        "downloaded": True,
        "selected_in_hireex": True,
    }
    assert (40, 100, "downloading") in progress
    # No variant needed: Hireex sends the context window with every call.
    assert "/api/create" not in ollama.paths()
    assert api.model == model
    assert "8192-token context window with every call" in _text(result)


@pytest.mark.asyncio
async def test_pull_can_also_register_the_variant() -> None:
    model = TIER_MODEL["small"]
    ollama = FakeOllama(installed=[model])
    api = FakeHireex()
    result = await _call(
        _deps(api, ollama),
        "pull_model",
        {"model": model, "confirm": True, "register_variant": True},
    )
    assert result.structured_content["variant"] == variant_name(model)
    create = next(body for path, body in ollama.calls if path == "/api/create")
    assert create == {
        "model": variant_name(model),
        "from": model,
        "parameters": {"num_ctx": HIREEX_NUM_CTX},
        "stream": False,
    }
    # Hireex still uses the model itself.
    assert api.model == model


@pytest.mark.asyncio
async def test_pull_of_an_installed_model_skips_the_download() -> None:
    model = TIER_MODEL["small"]
    ollama = FakeOllama(installed=[model])
    result = await _call(
        _deps(ollama=ollama), "pull_model", {"model": model, "confirm": True}
    )
    assert result.structured_content["downloaded"] is False
    assert "/api/pull" not in ollama.paths()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://192.0.2.10:11434",  # another machine
        "http://169.254.169.254",  # cloud metadata
        "http://user:secret@127.0.0.1:11434",  # credentials
        "file:///etc/passwd",
    ],
)
async def test_pull_refuses_a_non_local_ollama(url: str) -> None:
    ollama = FakeOllama()
    result = await _call(
        _deps(ollama=ollama, ollama_url=url),
        "pull_model",
        {"model": TIER_MODEL["small"], "confirm": True},
    )
    assert result.is_error
    assert result.structured_content["reason"] == "ollama_address_refused"
    assert ollama.calls == []


@pytest.mark.asyncio
async def test_pull_refuses_bad_names_and_full_disks() -> None:
    bad = await _call(_deps(), "pull_model", {"model": "../../etc", "confirm": True})
    assert bad.structured_content["reason"] == "invalid_model_name"
    full = await _call(
        _deps(hw=_hw(free=1.0)),
        "pull_model",
        {"model": TIER_MODEL["large"], "confirm": True},
    )
    assert full.structured_content["reason"] == "not_enough_disk"
    # An installed model needs no disk space: it is only registered.
    present = await _call(
        _deps(
            FakeHireex(), FakeOllama(installed=[TIER_MODEL["large"]]), hw=_hw(free=1.0)
        ),
        "pull_model",
        {"model": TIER_MODEL["large"], "confirm": True},
    )
    assert present.structured_content["ok"] is True


@pytest.mark.asyncio
async def test_local_ollama_url_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await local_ollama_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    with pytest.raises(NotLocalError):
        await local_ollama_url("http://192.0.2.10:11434")
    with pytest.raises(BlockedAddressError):
        await local_ollama_url("http://169.254.169.254")
    with pytest.raises(LocalModelError):
        await local_ollama_url("ftp://127.0.0.1")

    def resolve(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        address = {
            "rebind.example.com": "203.0.113.5",
            "meta.example.com": "169.254.169.254",
        }[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 11434))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    with pytest.raises(NotLocalError):
        await local_ollama_url("http://rebind.example.com:11434")
    with pytest.raises(BlockedAddressError):
        await local_ollama_url("http://meta.example.com:11434")


def test_model_names() -> None:
    assert valid_model_name("ministral-3:8b")
    assert valid_model_name("qwen3:4b-instruct-2507-q4_K_M")
    assert not valid_model_name("http://x/y")
    assert not valid_model_name("a b")
    assert variant_name("granite4") == "hireex-granite4:latest"
    assert variant_name("hireex-granite4:latest") == "hireex-granite4:latest"


# --------------------------------------------------------------------------- #
# set_cv
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_set_cv_from_a_file_strips_trait_keys(tmp_path: Path) -> None:
    cv = tmp_path / "cv.md"
    cv.write_text("# Backend engineer\nPython, PostgreSQL")
    api = FakeHireex(mode="local", available=True)
    result = await _call(_deps(api), "set_cv", {"path": str(cv)})
    assert not result.is_error, _text(result)
    assert "Target roles: Backend Engineer" in _text(result)
    assert api.committed is not None
    assert "psych_traits" not in api.committed
    assert "adhd" not in api.committed["candidateProfile"]
    assert "POST /settings/auto_profile" in api.paths()


@pytest.mark.asyncio
async def test_set_cv_accepts_text() -> None:
    api = FakeHireex(mode="local", available=True)
    result = await _call(_deps(api), "set_cv", {"text": "Backend engineer, Python"})
    assert not result.is_error
    assert api.committed is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["own_key", "none"])
async def test_set_cv_refuses_without_a_local_model(mode: str) -> None:
    api = FakeHireex(mode=mode, available=True)
    result = await _call(_deps(api), "set_cv", {"text": "my CV"})
    assert result.is_error
    assert result.structured_content["reason"] == "local_model_required"
    assert "POST /settings/auto_profile" not in api.paths()


@pytest.mark.asyncio
async def test_set_cv_argument_checks(tmp_path: Path) -> None:
    api = FakeHireex(mode="local", available=True)
    both = await _call(_deps(api), "set_cv", {"path": "x", "text": "y"})
    neither = await _call(_deps(api), "set_cv", {})
    missing = await _call(_deps(api), "set_cv", {"path": str(tmp_path / "none.pdf")})
    (tmp_path / "cv.exe").write_bytes(b"x")
    wrong = await _call(_deps(api), "set_cv", {"path": str(tmp_path / "cv.exe")})
    assert [
        r.structured_content["reason"] for r in (both, neither, missing, wrong)
    ] == [
        "path_or_text",
        "path_or_text",
        "not_found",
        "unsupported_type",
    ]
    assert api.calls == []


# --------------------------------------------------------------------------- #
# sources and discovery
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_sources_start_off_and_only_chosen_ones_turn_on() -> None:
    api = FakeHireex()
    listed = await _call(_deps(api), "list_sources")
    assert [s["enabled"] for s in listed.structured_content["sources"]] == [False] * 4
    assert "[off]" in _text(listed)
    chosen = await _call(_deps(api), "choose_sources", {"names": ["remoteok", "lever"]})
    assert chosen.structured_content["enabled"] == ["lever", "remoteok"]
    assert api.flags == {
        "greenhouse": False,
        "lever": True,
        "ashby": False,
        "remoteok": True,
    }
    cleared = await _call(_deps(api), "choose_sources", {"names": []})
    assert cleared.structured_content["enabled"] == []
    assert not any(api.flags.values())


@pytest.mark.asyncio
async def test_choose_sources_rejects_unknown_names() -> None:
    api = FakeHireex()
    result = await _call(
        _deps(api), "choose_sources", {"names": ["remoteok", "elsewhere"]}
    )
    assert result.is_error
    assert result.structured_content["unknown"] == ["elsewhere"]
    assert "POST /settings" not in api.paths()


@pytest.mark.asyncio
async def test_discovery_needs_a_source_first() -> None:
    api = FakeHireex()
    refused = await _call(_deps(api), "start_discovery")
    assert refused.is_error
    assert refused.structured_content["reason"] == "no_sources"
    assert "POST /procs/ingest/action" not in api.paths()
    api.flags["remoteok"] = True
    started = await _call(_deps(api), "start_discovery")
    assert not started.is_error
    assert started.structured_content["sources"] == ["remoteok"]
    assert "POST /procs/ingest/action" in api.paths()


def test_api_url_must_be_local() -> None:
    assert local_api_url("http://localhost:9090/api/") == "http://localhost:9090/api"
    for bad in (
        "http://192.0.2.1:8080/api",
        "http://u:p@127.0.0.1/api",
        "ftp://127.0.0.1/api",
    ):
        with pytest.raises(ValueError, match="HIREEX_MCP_API_URL"):
            local_api_url(bad)
