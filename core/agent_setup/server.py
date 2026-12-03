"""Local MCP server for first-run setup: CV, job sources, local model, discovery.

    hireex-mcp                  # stdio (what a coding agent spawns)
    hireex-mcp --http           # streamable HTTP on 127.0.0.1:8765/mcp
    python -m core.agent_setup  # same as hireex-mcp

Runs on the user's computer, never hosted. It drives the local Hireex API
(:mod:`core.agent_setup.hireex_api`, loopback only) and the local Ollama
server (:mod:`core.agent_setup.ollama`, loopback only). The HTTP transport
binds 127.0.0.1 and nothing else.

Tools, in the order an agent uses them: ``get_status``, ``check_hardware``,
``recommend_model``, ``pull_model``, ``set_cv``, ``list_sources``,
``choose_sources``, ``start_discovery``. Each returns plain text for the user
and the same facts as structured data.

What leaves the machine: ``pull_model`` downloads a model from the Ollama
registry, only with ``confirm: true`` (the user's consent), and
``start_discovery`` lets Hireex fetch postings from the public job boards the
user turned on. ``set_cv`` runs only when Hireex uses a local model, so the
CV is read by a model on this computer. Nothing else sends data anywhere.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult, TextContent

from core.agent_setup import hardware as hw_mod
from core.agent_setup.hireex_api import (
    HireexAPI,
    HireexAPIError,
    HireexUnavailableError,
    ui_url,
)
from core.agent_setup.ollama import (
    HIREEX_NUM_CTX,
    OllamaClient,
    OllamaError,
    base_model,
    local_ollama_url,
    valid_model_name,
    variant_name,
)
from core.agent_setup.tiers import load_tiers, model_entry, recommend
from core.llm.local import LocalModelError, local_num_ctx
from core.profile.traits import strip_excluded_profile_traits

GUIDE = "docs/agent-setup.md"
HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 8765
CV_SUFFIXES = {".pdf", ".docx", ".md", ".txt"}
CV_MAX_BYTES = 10 * 1024 * 1024  # the API's per-file limit
CV_MAX_CHARS = 200_000
SOURCE_NOTES = {
    "greenhouse": "Greenhouse: public job boards of companies that hire through Greenhouse",
    "lever": "Lever: public job boards of companies that hire through Lever",
    "ashby": "Ashby: public job boards of companies that hire through Ashby",
    "remoteok": "Remote OK: a public board of remote jobs",
}
START_COMMAND = (
    "docker run -d --name hireex -p 127.0.0.1:8080:8080 "
    "--add-host=host.docker.internal:host-gateway -v hireex-data:/data hireex"
)


@dataclass
class Deps:
    """What the tools talk to (replaced with fakes in tests)."""

    api: HireexAPI = field(default_factory=HireexAPI)
    ollama_url: str | None = None
    ollama_transport: httpx.AsyncBaseTransport | None = None
    probe_hardware: Callable[[], hw_mod.Hardware] = hw_mod.detect
    tiers: Callable[[], dict[str, Any]] = load_tiers


def _result(text: str, data: dict[str, Any], *, error: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=data,
        is_error=error,
    )


def _not_running(api: HireexAPI) -> CallToolResult:
    return _result(
        f"Hireex is not running at {ui_url(api.base_url)}. Start it first:\n"
        f"  {START_COMMAND}\n"
        f"then wait for the log line 'Open http://localhost:8080' (see {GUIDE}).",
        {"running": False, "api_url": api.base_url},
        error=True,
    )


def _api_error(exc: HireexAPIError) -> CallToolResult:
    detail = exc.detail.get("detail") if isinstance(exc.detail, dict) else exc.detail
    return _result(
        f"Hireex refused the request ({exc.status}): {detail}",
        {"ok": False, "status": exc.status, "detail": exc.detail},
        error=True,
    )


async def _ollama(deps: Deps) -> OllamaClient:
    url = await local_ollama_url(deps.ollama_url)
    return OllamaClient(url, transport=deps.ollama_transport)


def _read_cv(path: str | None, text: str | None) -> tuple[str, bytes] | CallToolResult:
    """The CV as (file name, bytes), or a refusal the tool returns as is."""

    def refuse(message: str, reason: str) -> CallToolResult:
        return _result(message, {"ok": False, "reason": reason}, error=True)

    if bool(path) == bool(text):
        return refuse(
            "Give exactly one: path (a .pdf, .docx, .md or .txt file) or text.",
            "path_or_text",
        )
    if text:
        if len(text) > CV_MAX_CHARS:
            return refuse("The text is too long.", "too_large")
        return "cv.txt", text.encode("utf-8")
    file = Path(path or "").expanduser()
    if not file.is_file():
        return refuse(f"No file at {file}.", "not_found")
    if file.suffix.lower() not in CV_SUFFIXES:
        return refuse("Use a .pdf, .docx, .md or .txt file.", "unsupported_type")
    if file.stat().st_size > CV_MAX_BYTES:
        return refuse("The file is larger than 10 MB.", "too_large")
    return file.name, file.read_bytes()


def _profile_summary(profile: dict[str, Any]) -> str:
    section = profile.get("candidateProfile") or {}
    lines = []
    if section.get("identity"):
        lines.append(f"- Who: {section['identity']}")
    if section.get("total_years"):
        lines.append(f"- Years of experience: {section['total_years']}")
    if section.get("target_roles"):
        lines.append("- Target roles: " + ", ".join(section["target_roles"][:5]))
    tools = (profile.get("core") or {}).get("tools") or []
    if tools:
        lines.append("- Main skills: " + ", ".join(tools[:8]))
    return "\n".join(lines) or "- (the model found little to extract; check the CV)"


def build_server(deps: Deps | None = None) -> MCPServer:  # noqa: PLR0915 - one closure per tool
    """The MCP server with every setup tool bound to ``deps``."""
    deps = deps or Deps()
    mcp = MCPServer(
        "hireex-setup",
        instructions=(
            "Local setup assistant for Hireex. Use the tools in order: get_status, "
            "check_hardware, recommend_model, pull_model (only after the user agrees "
            "to the download), set_cv, list_sources, choose_sources, start_discovery. "
            f"Ask the user simple questions; the user guide is {GUIDE}."
        ),
    )

    @mcp.tool()
    async def get_status() -> CallToolResult:
        """Show whether Hireex runs and what setup still needs (model, sources, discovery)."""
        api = deps.api
        try:
            status = await api.setup_status()
            llm = await api.llm_status()
            discovery = await api.discovery_state()
        except HireexUnavailableError:
            return _not_running(api)
        except HireexAPIError as exc:
            return _api_error(exc)
        enabled = status.get("sources_enabled") or []
        available = status.get("sources_available") or []
        if llm.get("mode") == "local":
            ready = (
                "ready" if llm.get("available") else f"not ready: {llm.get('message')}"
            )
            model_line = f"local model {llm.get('model') or '(none chosen)'}, {ready}"
        elif llm.get("mode") == "own_key":
            model_line = "an online provider on your own key"
        else:
            model_line = "not set up (AI features are off)"
        if not (status.get("llm") or {}).get("configured"):
            next_step = "choose a local model: check_hardware, then recommend_model"
        elif not enabled:
            next_step = "turn on job sources: list_sources, then choose_sources"
        else:
            next_step = "start_discovery, then open Hireex to review the matches"
        text = (
            f"Hireex is running at {ui_url(api.base_url)}.\n"
            f"- AI model: {model_line}\n"
            f"- Job sources on: {', '.join(enabled) or 'none'} ({len(enabled)} of {len(available)})\n"
            f"- Discovery: {discovery.get('state') or 'idle'}\n"
            f"Next: {next_step}."
        )
        return _result(
            text,
            {
                "running": True,
                "ui_url": ui_url(api.base_url),
                "setup": status,
                "llm": llm,
                "discovery": discovery,
                "next_step": next_step,
            },
        )

    @mcp.tool()
    async def check_hardware() -> CallToolResult:
        """Read this computer's memory, CPU, GPU and free disk (read-only, no network)."""
        hw = deps.probe_hardware()
        return _result(hw_mod.describe(hw), {"hardware": hw.as_dict()})

    @mcp.tool()
    async def recommend_model(
        ram_gb: float | None = None, vram_gb: float | None = None
    ) -> CallToolResult:
        """Recommend the default local model (ministral-3:3b) and the larger ones that fit.

        Pass ram_gb / vram_gb only when the user tells you their computer's figures
        (for example when check_hardware runs inside a container).
        """
        hw = deps.probe_hardware()
        installed: set[str] = set()
        try:
            names = await (await _ollama(deps)).installed()
            installed = {base_model(n) for n in names}
        except (LocalModelError, OllamaError):
            pass
        rec = recommend(
            hw, ram_gb=ram_gb, vram_gb=vram_gb, installed=installed, data=deps.tiers()
        )
        chosen = rec["default"]
        basis = (
            f"This computer has {rec['memory_gb']:g} GB of {rec['memory_basis']} "
            f"(tier: {rec['tier_label']})."
            if rec["memory_gb"]
            else "The memory could not be read: ask the user how much memory the "
            "computer has and call recommend_model with ram_gb."
        )
        lines = [
            f"Recommended: {chosen['model']}, a {chosen.get('download_gb', 0):g} GB "
            f"download, licence {chosen.get('licence', 'unknown')}"
            + (" (already installed)." if chosen["installed"] else "."),
            basis,
        ]
        result = chosen.get("results") or {}
        if result:
            lines.append(
                f"It scored best and fastest on the 20-posting test: valid output for "
                f"{result['valid_rate']:.0%}, the expected fit for "
                f"{result['exact_band_agreement']:.0%} (within one band: "
                f"{result['within_one_band_agreement']:.0%}), about "
                f"{result['median_latency_s']:g} s per posting on the test machine."
            )
        if rec["alternatives"]:
            lines.append(
                "Larger alternatives that fit this computer: "
                + "; ".join(
                    f"{alt['model']} ({alt.get('download_gb', 0):g} GB, expected fit "
                    f"{alt['results']['exact_band_agreement']:.0%}, about "
                    f"{alt['results']['median_latency_s']:g} s per posting)"
                    for alt in rec["alternatives"]
                )
                + ". They ranked the postings the same way, matched the expected fit "
                "less often and are slower."
            )
        if rec["below_smallest_tier"]:
            lines.append(
                "This computer has less memory than the smallest tier; expect it to be slow."
            )
        lines.append(
            "Ask the user before downloading; then call pull_model with confirm: true."
        )
        return _result("\n".join(lines), rec)

    @mcp.tool()
    async def pull_model(
        model: str,
        ctx: Context,
        confirm: bool = False,
        use_in_hireex: bool = True,
        register_variant: bool = False,
    ) -> CallToolResult:
        """Download a model into the local Ollama (needs confirm: true from the user) and use it.

        Without confirm: true nothing is downloaded. With use_in_hireex the model is
        selected as Hireex's local model; Hireex sets the context window on every call.
        register_variant (optional) also registers hireex-<model> with that context
        window stored in Ollama, for other tools on the OpenAI-compatible endpoint.
        """
        if not valid_model_name(model):
            return _result(
                f"'{model}' is not an Ollama model name (expected something like family:tag).",
                {"ok": False, "reason": "invalid_model_name"},
                error=True,
            )
        entry = model_entry(deps.tiers(), base_model(model)) or {}
        download_gb = entry.get("download_gb")
        size_text = (
            f"about {download_gb:g} GB" if download_gb else "a size Ollama reports"
        )
        try:
            ollama = await _ollama(deps)
        except LocalModelError as exc:
            return _result(
                f"Cannot use that Ollama address: {exc}",
                {"ok": False, "reason": "ollama_address_refused", "detail": str(exc)},
                error=True,
            )
        if not confirm:
            return _result(
                f"Not downloaded. {model} is {size_text} from the Ollama registry into "
                f"Ollama on this computer. Ask the user whether to download it, then call "
                f"pull_model again with confirm: true.",
                {
                    "ok": False,
                    "reason": "confirmation_required",
                    "model": model,
                    "download_gb": download_gb,
                },
                error=True,
            )
        base = base_model(model)
        try:
            installed = await ollama.installed()
            downloaded = False
            if base not in installed and f"{base}:latest" not in installed:
                free_gb = deps.probe_hardware().free_disk_gb
                if download_gb and free_gb is not None and free_gb < download_gb * 1.2:
                    return _result(
                        f"Not downloaded: {model} needs about {download_gb:g} GB but only "
                        f"{free_gb:g} GB of disk is free. Free some space or pick a "
                        "smaller tier.",
                        {
                            "ok": False,
                            "reason": "not_enough_disk",
                            "free_disk_gb": free_gb,
                        },
                        error=True,
                    )

                async def progress(done: int, total: int | None, status: str) -> None:
                    await ctx.report_progress(done, total, message=status)

                await ollama.pull(base, progress)
                downloaded = True
            variant = (
                await ollama.create_variant(base, HIREEX_NUM_CTX)
                if register_variant
                else None
            )
        except OllamaError as exc:
            return _result(
                str(exc), {"ok": False, "reason": "ollama_error"}, error=True
            )
        lines = [
            (
                f"Downloaded {base}."
                if downloaded
                else f"{base} was already installed; nothing downloaded."
            )
        ]
        if variant:
            lines.append(
                f"Also registered {variant} (same files, {HIREEX_NUM_CTX}-token context "
                "stored in Ollama)."
            )
        selected = False
        if use_in_hireex:
            try:
                await deps.api.use_local_model(base)
                selected = True
                lines.append(
                    f"Hireex now uses {base} as its local model and sends a "
                    f"{local_num_ctx()}-token context window with every call."
                )
            except HireexUnavailableError:
                lines.append("Hireex is not running, so it was not selected there yet.")
            except HireexAPIError as exc:
                lines.append(f"Hireex did not accept it ({exc.status}): {exc.detail}")
        return _result(
            "\n".join(lines),
            {
                "ok": True,
                "model": base,
                "variant": variant,
                "downloaded": downloaded,
                "selected_in_hireex": selected,
            },
        )

    @mcp.tool()
    async def set_cv(
        path: str | None = None, text: str | None = None
    ) -> CallToolResult:
        """Make the user's profile from their CV: a file path on this computer or pasted text.

        The local model reads the CV and Hireex saves the profile (psychological or health
        traits are never kept). Runs only when Hireex uses a local model.
        """
        cv = await anyio.to_thread.run_sync(_read_cv, path, text)
        if isinstance(cv, CallToolResult):
            return cv
        filename, content = cv
        api = deps.api
        try:
            llm = await api.llm_status()
        except HireexUnavailableError:
            return _not_running(api)
        except HireexAPIError as exc:
            return _api_error(exc)
        if llm.get("mode") != "local":
            return _result(
                "Not sent. Hireex is not set to a local model, and set_cv only runs with one so "
                "the CV is read on this computer. Set up a local model first "
                "(recommend_model, then pull_model), or upload the CV in Hireex yourself.",
                {
                    "ok": False,
                    "reason": "local_model_required",
                    "mode": llm.get("mode"),
                },
                error=True,
            )
        if not llm.get("available"):
            return _result(
                f"The local model is not ready: {llm.get('message')}",
                {"ok": False, "reason": "local_model_unavailable"},
                error=True,
            )
        try:
            draft = await api.draft_profile(filename, content)
            profile = strip_excluded_profile_traits(draft.get("draft_profile") or {})
            saved = await api.commit_profile(profile)
        except HireexUnavailableError:
            return _not_running(api)
        except HireexAPIError as exc:
            return _api_error(exc)
        warnings = draft.get("warnings") or []
        text_out = (
            "Saved your profile from the CV:\n"
            + _profile_summary(profile)
            + "\nReview or edit it in Hireex settings."
            + ("\nNotes: " + "; ".join(warnings) if warnings else "")
        )
        return _result(
            text_out,
            {"ok": True, "profile": profile, "saved": saved, "warnings": warnings},
        )

    async def _sources() -> tuple[list[str], list[str]] | CallToolResult:
        try:
            status = await deps.api.setup_status()
        except HireexUnavailableError:
            return _not_running(deps.api)
        except HireexAPIError as exc:
            return _api_error(exc)
        return list(status.get("sources_available") or []), list(
            status.get("sources_enabled") or []
        )

    @mcp.tool()
    async def list_sources() -> CallToolResult:
        """List the job sources Hireex can search; every source starts off."""
        found = await _sources()
        if isinstance(found, CallToolResult):
            return found
        available, enabled = found
        lines = ["Job sources (all start off; you choose which to turn on):"]
        for name in available:
            state = "on" if name in enabled else "off"
            lines.append(
                f"- {name} [{state}]: {SOURCE_NOTES.get(name, 'public job board')}"
            )
        lines.append(
            "Discovery downloads public job postings from the sources that are on. "
            "Ask the user which to use, then call choose_sources."
        )
        sources = [
            {
                "name": n,
                "enabled": n in enabled,
                "description": SOURCE_NOTES.get(n, "public job board"),
            }
            for n in available
        ]
        return _result("\n".join(lines), {"sources": sources})

    @mcp.tool()
    async def choose_sources(names: list[str]) -> CallToolResult:
        """Turn on exactly these job sources (the rest stay off). An empty list turns all off."""
        found = await _sources()
        if isinstance(found, CallToolResult):
            return found
        available, _ = found
        unknown = sorted(set(names) - set(available))
        if unknown:
            return _result(
                f"Unknown source(s): {', '.join(unknown)}. Available: {', '.join(available)}.",
                {
                    "ok": False,
                    "reason": "unknown_source",
                    "unknown": unknown,
                    "available": available,
                },
                error=True,
            )
        flags = {name: name in names for name in available}
        try:
            await deps.api.set_sources(flags)
        except HireexUnavailableError:
            return _not_running(deps.api)
        except HireexAPIError as exc:
            return _api_error(exc)
        on = [n for n in available if flags[n]]
        off = [n for n in available if not flags[n]]
        return _result(
            f"On: {', '.join(on) or 'none'}. Off: {', '.join(off) or 'none'}.",
            {"ok": True, "enabled": on, "disabled": off},
        )

    @mcp.tool()
    async def start_discovery() -> CallToolResult:
        """Start one discovery run over the job sources the user turned on."""
        found = await _sources()
        if isinstance(found, CallToolResult):
            return found
        _, enabled = found
        if not enabled:
            return _result(
                "No job source is on yet. Ask the user which to use (list_sources, then choose_sources).",
                {"ok": False, "reason": "no_sources"},
                error=True,
            )
        try:
            state = await deps.api.start_discovery()
        except HireexUnavailableError:
            return _not_running(deps.api)
        except HireexAPIError as exc:
            return _api_error(exc)
        return _result(
            f"Discovery started. It fetches public postings from: {', '.join(enabled)}. "
            f"Check progress with get_status; matches appear in Hireex at {ui_url(deps.api.base_url)}.",
            {"ok": True, "sources": enabled, "discovery": state},
        )

    return mcp


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="hireex-mcp",
        description="Local Hireex setup server for coding agents (MCP). Never hosted.",
    )
    parser.add_argument(
        "--http",
        action="store_true",
        help=f"serve streamable HTTP on {HTTP_HOST} instead of stdio",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_HTTP_PORT, help="HTTP port")
    args = parser.parse_args(argv)
    server = build_server()
    if args.http:
        server.run("streamable-http", host=HTTP_HOST, port=args.port)
    else:
        server.run("stdio")


__all__ = ["Deps", "build_server", "main", "variant_name"]
