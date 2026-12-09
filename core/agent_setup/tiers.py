"""Model tiers: which tested local model to recommend for this computer.

``core/llm/model_tiers.json`` lists the pre-tested models (results of the
synthetic scoring test, ``docs/model-tiers.md``,
``scripts/eval_model_tiers.py``) and three memory tiers. Every tier has the
same default, ``default_model`` (the model that scored best and fastest), and
lists the larger tested models that fit it as alternatives. A tier fits when
the memory a model can use reaches its ``min_memory_gb``; the computer's tier
is the largest that fits. Usable memory is:

- Apple Silicon (memory shared with the GPU): the RAM;
- a discrete GPU with at least as much video memory as the RAM: the VRAM;
- otherwise the RAM (the model then runs on the CPU, slower).

A user's own figures (``ram_gb``, ``vram_gb``) replace the detected ones.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.agent_setup.hardware import Hardware

TIERS_PATH = Path(__file__).resolve().parents[1] / "llm" / "model_tiers.json"
# Reported totals sit slightly under the nominal size (e.g. 15.5 GiB on a
# 16 GB machine); a tier still fits within this margin.
FIT_MARGIN = 0.9


def load_tiers(path: Path = TIERS_PATH) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def model_entry(data: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The tested-model record for ``name`` (``None`` when untested)."""
    return next((m for m in data["models"] if m["model"] == name), None)


def usable_memory(
    hw: Hardware | None,
    *,
    ram_gb: float | None = None,
    vram_gb: float | None = None,
) -> tuple[float | None, str]:
    """Memory a local model can use, and how it was decided."""
    ram = ram_gb if ram_gb is not None else (hw.ram_gb if hw else None)
    vram = vram_gb if vram_gb is not None else (hw.max_vram_gb if hw else None)
    if hw is not None and hw.unified_memory and vram_gb is None:
        return ram, "memory shared by the CPU and GPU"
    if vram and (ram is None or vram >= ram):
        return vram, "GPU video memory"
    if ram is None:
        return None, "unknown"
    if vram:
        return (
            ram,
            "system memory (larger than the GPU's; the model runs partly on the CPU)",
        )
    return ram, "system memory (no GPU found; the model runs on the CPU)"


def _fits(min_memory_gb: float, memory_gb: float | None) -> bool:
    return memory_gb is None or min_memory_gb * FIT_MARGIN <= memory_gb


def pick_tier(tiers: list[dict[str, Any]], memory_gb: float | None) -> dict[str, Any]:
    """The largest tier whose ``min_memory_gb`` fits; the smallest if none does."""
    ordered = sorted(tiers, key=lambda t: t["min_memory_gb"])
    if memory_gb is None:
        return ordered[0]
    fitting = [t for t in ordered if _fits(t["min_memory_gb"], memory_gb)]
    return fitting[-1] if fitting else ordered[0]


def recommend(
    hw: Hardware | None,
    *,
    ram_gb: float | None = None,
    vram_gb: float | None = None,
    installed: set[str] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The tier, its default model and its alternatives, marked ``installed``."""
    data = data or load_tiers()
    memory, basis = usable_memory(hw, ram_gb=ram_gb, vram_gb=vram_gb)
    tier = pick_tier(data["tiers"], memory)
    installed = installed or set()

    def described(name: str) -> dict[str, Any]:
        entry = dict(model_entry(data, name) or {"model": name})
        entry["installed"] = name in installed
        entry["fits"] = _fits(entry.get("min_memory_gb", 0), memory)
        return entry

    default = described(tier["default"])
    return {
        "memory_gb": memory,
        "memory_basis": basis,
        "tier": tier["id"],
        "tier_label": tier["label"],
        "recommended": default["model"],
        "default": default,
        "alternatives": [described(name) for name in tier["alternatives"]],
        "below_smallest_tier": memory is not None and memory < 8 * FIT_MARGIN,
        "tested": data.get("tested"),
    }


__all__ = [
    "TIERS_PATH",
    "load_tiers",
    "model_entry",
    "pick_tier",
    "recommend",
    "usable_memory",
]
