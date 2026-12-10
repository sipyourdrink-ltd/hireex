"""Small, explicit Ollama choices; memory is advice about the Hireex server.

Sizes are approximate registry downloads, not RAM requirements or benchmarks.
The Ollama server may be a different computer. Installed/custom choices always
remain available, regardless of the conservative memory recommendation.
"""

from __future__ import annotations

import os
import platform
from pathlib import Path

import psutil  # type: ignore[import-untyped]
from pydantic import BaseModel

DEFAULT_LOCAL_MODEL = "qwen2.5:1.5b-instruct"
DEFAULT_LOCAL_URL = "http://localhost:11434"


class LocalModelOption(BaseModel):
    id: str
    label: str
    download_bytes: int | None = None
    installed: bool = False


# Registry metadata checked 2026-12-09. Exact instruct tags avoid silently
# selecting the Qwen3 thinking variant. See docs/local-models.md for sources.
LOCAL_MODEL_PRESETS = (
    LocalModelOption(id=DEFAULT_LOCAL_MODEL, label="Qwen 2.5 · 1.5B", download_bytes=986_000_000),
    LocalModelOption(id="qwen3:4b-instruct", label="Qwen 3 · 4B", download_bytes=2_500_000_000),
    LocalModelOption(id="qwen2.5:7b-instruct", label="Qwen 2.5 · 7B", download_bytes=4_700_000_000),
    LocalModelOption(
        id="qwen2.5:14b-instruct", label="Qwen 2.5 · 14B", download_bytes=9_000_000_000
    ),
)


def server_memory_gb() -> float | None:
    """Memory visible to Hireex, bounded by a Linux container's memory limit."""

    try:
        total = int(psutil.virtual_memory().total)
    except (OSError, ValueError, AttributeError):
        return None
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            limit = int(Path(path).read_text().strip())
        except (OSError, ValueError):
            continue
        if limit > 0:
            total = min(total, limit)
    return round(total / 1024**3, 1) if total > 0 else None


def recommended_model(memory_gb: float | None) -> str:
    # Around 8 GiB is an advisory starting point for the balanced 4B model.
    # Never automatically pick the largest model merely because RAM exists.
    return (
        "qwen3:4b-instruct" if memory_gb is not None and memory_gb >= 7.5 else DEFAULT_LOCAL_MODEL
    )


def model_choices(
    installed: dict[str, int], saved_model: str | None = None
) -> list[LocalModelOption]:
    choices = {item.id: item.model_copy() for item in LOCAL_MODEL_PRESETS}
    for name, size in installed.items():
        if name in choices:
            choices[name] = choices[name].model_copy(update={"installed": True})
        else:
            choices[name] = LocalModelOption(
                id=name,
                label=name,
                download_bytes=size or None,
                installed=True,
            )
    if saved_model and saved_model not in choices:
        choices[saved_model] = LocalModelOption(id=saved_model, label=saved_model)
    return list(choices.values())


def _hardware() -> dict[str, object]:
    """MCP's compatibility view of the same container-aware memory advice."""
    memory = server_memory_gb()
    return {
        "platform": platform.system(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count() or 0,
        "memory_gb": memory,
        "supports_local_model": bool(memory and memory >= 7.5),
    }


def _recommendation() -> dict[str, object]:
    return {
        "model": recommended_model(server_memory_gb()),
        "reason": "advice based on memory visible to the Hireex server",
        "requires_pull": True,
        "requires_confirmation": True,
    }
