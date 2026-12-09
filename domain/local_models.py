"""Hardware-aware local Ollama setup: snapshot, recommendation, bounded pull.

The MCP setup tools (``mcp/tools.py``) already measure this machine and
recommend a model for its memory; this module is the same logic as a
dependency-free domain service the settings API can call. It reuses the
MCP helpers instead of duplicating the memory tiers, so the two surfaces
can never disagree.

A pull is explicit and bounded:

* only a fixed allowlist of known model names may be pulled (no URL, no
  arbitrary registry reference, no provider fallback);
* the runner is the local ``ollama`` binary found on ``PATH`` (or an
  explicit absolute override), invoked through
  ``asyncio.create_subprocess_exec`` -- never a shell -- with no ambient
  proxy environment and a hard timeout;
* any outcome is reported as a safe status string; subprocess output
  details (which may carry paths or registry text) are never returned.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import platform
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal


def _memory_bytes() -> int | None:
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return None
    if not isinstance(pages, int) or not isinstance(page_size, int):
        return None
    return pages * page_size


def _hardware() -> dict[str, Any]:
    memory = _memory_bytes()
    memory_gb = round(memory / (1024**3), 1) if memory else None
    cpu_count = os.cpu_count() or 0
    return {
        "platform": platform.system(),
        "machine": platform.machine(),
        "cpu_count": cpu_count,
        "memory_gb": memory_gb,
        "supports_local_model": bool(memory_gb and memory_gb >= 8 and cpu_count >= 4),
    }


def _recommendation() -> dict[str, Any]:
    memory_gb = _hardware()["memory_gb"] or 0
    if memory_gb >= 32:
        model, reason = "qwen2.5:14b-instruct", "32 GB or more of memory"
    elif memory_gb >= 16:
        model, reason = "qwen2.5:7b-instruct", "16 GB or more of memory"
    elif memory_gb >= 8:
        model, reason = "qwen2.5:3b-instruct", "at least 8 GB of memory"
    else:
        model, reason = "qwen2.5:1.5b-instruct", "less than 8 GB of memory"
    return {
        "model": model,
        "reason": reason,
        "requires_pull": True,
        "requires_confirmation": True,
    }

OLLAMA_BIN_ENV = "HIREEX_OLLAMA_BIN"
OLLAMA_BIN_NAME = "ollama"
PULL_TIMEOUT_SECONDS = 300.0
MAX_PULL_OUTPUT_BYTES = 64 * 1024

PullStatus = Literal[
    "pulled",
    "timeout",
    "failed",
    "not_installed",
    "not_allowed",
    "invalid_model",
]

# Bounded allowlist: exactly the models the hardware tiers can recommend,
# each with its ``:latest`` alias. Nothing outside this set is ever pulled.
KNOWN_MODELS: tuple[str, ...] = (
    "qwen2.5:14b-instruct",
    "qwen2.5:14b-instruct:latest",
    "qwen2.5:7b-instruct",
    "qwen2.5:7b-instruct:latest",
    "qwen2.5:3b-instruct",
    "qwen2.5:3b-instruct:latest",
    "qwen2.5:1.5b-instruct",
    "qwen2.5:1.5b-instruct:latest",
)
_KNOWN_MODELS = frozenset(KNOWN_MODELS)

# Runner signature: model name in, safe result dict out (never raw output).
PullRunner = Callable[[str], Awaitable[dict[str, Any]]]


class LocalModelError(Exception):
    """A safe refusal whose message may be returned to the caller."""

    def __init__(self, status: PullStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def hardware_snapshot() -> dict[str, Any]:
    """Public snapshot of this machine via ``os``/``platform`` (MCP reuse)."""

    return _hardware()


def recommendation() -> dict[str, Any]:
    """Memory-tier recommendation (MCP reuse); never pulls anything."""

    return _recommendation()


def recommendations_payload() -> dict[str, Any]:
    """The full ``GET /api/llm/local/recommendations`` body."""

    hardware = hardware_snapshot()
    rec = recommendation()
    return {
        "hardware": hardware,
        "recommended_model": rec["model"],
        "reason": rec["reason"],
        "requires_pull": rec["requires_pull"],
        "requires_confirmation": rec["requires_confirmation"],
        "known_models": list(KNOWN_MODELS),
        "ollama_installed": ollama_binary() is not None,
    }


def checked_model(name: object) -> str:
    """Return ``name`` iff it is a known allowlisted model, else refuse."""

    if not isinstance(name, str) or name not in _KNOWN_MODELS:
        raise LocalModelError(
            "invalid_model",
            "model is not one of the known local models",
        )
    return name


def ollama_binary() -> Path | None:
    """The fixed local ``ollama`` binary, or ``None`` when not installed.

    ``HIREEX_OLLAMA_BIN`` must be an absolute executable path; otherwise the
    binary named ``ollama`` on ``PATH`` is used. No shell lookup is involved.
    """

    override = os.environ.get(OLLAMA_BIN_ENV)
    if override:
        candidate = Path(override)
        if candidate.is_absolute() and candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
        return None
    found = shutil.which(OLLAMA_BIN_NAME)
    if found is None:
        return None
    candidate = Path(found)
    return candidate if candidate.is_absolute() else None


async def _subprocess_pull(model: str, binary: Path) -> dict[str, Any]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.lower().endswith("_proxy")
    }
    try:
        process = await asyncio.create_subprocess_exec(
            str(binary),
            "pull",
            model,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=environment,
        )
    except OSError:
        return {"ok": False, "status": "failed", "model": model}
    try:
        stdout, _ = await asyncio.wait_for(
            process.communicate(), timeout=PULL_TIMEOUT_SECONDS
        )
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        return {"ok": False, "status": "timeout", "model": model}
    if len(stdout) > MAX_PULL_OUTPUT_BYTES:
        return {"ok": False, "status": "failed", "model": model}
    if process.returncode != 0:
        return {"ok": False, "status": "failed", "model": model}
    return {"ok": True, "status": "pulled", "model": model}


async def pull_model(name: object, *, runner: PullRunner | None = None) -> dict[str, Any]:
    """Pull one allowlisted model exactly once; never picks a fallback.

    ``runner`` is the test seam (a fake that records calls); production
    uses the fixed local binary. An unknown model is refused before any
    runner or binary is touched.
    """

    try:
        model = checked_model(name)
    except LocalModelError as error:
        return {"ok": False, "status": error.status, "model": None, "message": error.message}
    if runner is not None:
        try:
            result = await runner(model)
        except TimeoutError:
            return {"ok": False, "status": "timeout", "model": model}
        except Exception:
            return {"ok": False, "status": "failed", "model": model}
        if not isinstance(result, dict):
            return {"ok": False, "status": "failed", "model": model}
        result.setdefault("model", model)
        result.setdefault("ok", result.get("status") == "pulled")
        return result
    binary = ollama_binary()
    if binary is None:
        return {
            "ok": False,
            "status": "not_installed",
            "model": model,
            "message": "the local Ollama binary is not installed on this machine",
        }
    return await _subprocess_pull(model, binary)


__all__ = [
    "KNOWN_MODELS",
    "LocalModelError",
    "PULL_TIMEOUT_SECONDS",
    "checked_model",
    "hardware_snapshot",
    "ollama_binary",
    "pull_model",
    "recommendation",
    "recommendations_payload",
]
