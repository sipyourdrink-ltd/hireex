"""Read-only hardware facts for picking a local model: memory, CPU, GPU, free disk.

Nothing here uses the network. Each probe runs a fixed command with no shell
and a short timeout, and a probe that is missing or fails is skipped:

- macOS: ``sysctl`` (memory, CPU name) and ``system_profiler
  SPDisplaysDataType -json`` (GPU). Apple Silicon GPUs share the system
  memory, so their usable model memory is the RAM.
- Linux: ``/proc/meminfo`` (memory), ``nvidia-smi`` and ``rocm-smi`` when
  installed (GPU name and VRAM), ``/proc/cpuinfo`` (CPU name).
- Elsewhere: total memory from :mod:`psutil`.

Inside a container the figures describe the container, not the computer;
:attr:`Hardware.in_container` says so and the caller asks the user instead.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
from typing import Any

GIB = 1024**3

Runner = Callable[[list[str]], str | None]


def run_command(argv: list[str]) -> str | None:
    """Run ``argv`` (no shell, 10 s timeout); return stdout or ``None``."""
    exe = shutil.which(argv[0])
    if exe is None:
        return None
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [exe, *argv[1:]],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


@dataclass
class GPU:
    name: str
    vram_gb: float | None = None
    kind: str = "discrete"  # "discrete" or "unified" (shares system memory)


@dataclass
class Hardware:
    os: str
    arch: str
    cpu: str | None = None
    ram_gb: float | None = None
    gpus: list[GPU] = field(default_factory=list)
    free_disk_gb: float | None = None
    in_container: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def unified_memory(self) -> bool:
        return any(g.kind == "unified" for g in self.gpus)

    @property
    def max_vram_gb(self) -> float | None:
        values = [g.vram_gb for g in self.gpus if g.kind == "discrete" and g.vram_gb]
        return max(values) if values else None

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["unified_memory"] = self.unified_memory
        data["max_vram_gb"] = self.max_vram_gb
        return data


def _gb(value: float) -> float:
    return round(value / GIB, 1)


def parse_meminfo(text: str) -> float | None:
    """``MemTotal`` from ``/proc/meminfo`` in GiB."""
    match = re.search(r"^MemTotal:\s+(\d+)\s*kB", text, re.MULTILINE)
    return _gb(int(match.group(1)) * 1024) if match else None


def parse_nvidia_smi(text: str) -> list[GPU]:
    """``nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits``."""
    gpus = []
    for line in text.strip().splitlines():
        name, _, mib = line.rpartition(",")
        try:
            gpus.append(GPU(name=name.strip(), vram_gb=round(float(mib) / 1024, 1)))
        except ValueError:
            continue
    return gpus


def parse_rocm_smi(text: str) -> list[GPU]:
    """``rocm-smi --showproductname --showmeminfo vram --json``."""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    gpus = []
    for card in data.values() if isinstance(data, dict) else []:
        if not isinstance(card, dict):
            continue
        total = next((v for k, v in card.items() if "VRAM Total Memory" in k), None)
        name = card.get("Card series") or card.get("Card model") or "AMD GPU"
        try:
            vram = _gb(float(total)) if total is not None else None
        except ValueError:
            vram = None
        gpus.append(GPU(name=str(name), vram_gb=vram))
    return gpus


def parse_system_profiler(text: str, ram_gb: float | None) -> list[GPU]:
    """``system_profiler SPDisplaysDataType -json`` on macOS."""
    try:
        displays = json.loads(text).get("SPDisplaysDataType") or []
    except (ValueError, AttributeError):
        return []
    gpus = []
    for item in displays:
        name = str(item.get("sppci_model") or item.get("_name") or "GPU")
        vram = item.get("spdisplays_vram") or item.get("_spdisplays_vram")
        if vram:
            match = re.match(r"\s*([\d.]+)\s*(GB|MB)", str(vram), re.IGNORECASE)
            size = None
            if match:
                size = float(match.group(1)) / (
                    1024 if match.group(2).upper() == "MB" else 1
                )
            gpus.append(GPU(name=name, vram_gb=round(size, 1) if size else None))
        else:
            # Apple Silicon: the GPU uses the shared system memory.
            gpus.append(GPU(name=name, vram_gb=ram_gb, kind="unified"))
    return gpus


def _in_container() -> bool:
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return True
    try:
        cgroup = Path("/proc/1/cgroup").read_text(encoding="utf-8")
    except OSError:
        return False
    return any(
        word in cgroup for word in ("docker", "containerd", "kubepods", "libpod")
    )


def detect(
    run: Runner = run_command,
    *,
    system: str | None = None,
    read_file: Callable[[str], str | None] | None = None,
) -> Hardware:
    """Collect what this machine reports; never raises for a missing probe."""

    def _read(path: str) -> str | None:
        try:
            return Path(path).read_text(encoding="utf-8")
        except OSError:
            return None

    read = read_file or _read
    os_name = system or platform.system()
    hw = Hardware(os=os_name, arch=platform.machine() or "unknown")

    if os_name == "Darwin":
        mem = run(["sysctl", "-n", "hw.memsize"])
        if mem and mem.strip().isdigit():
            hw.ram_gb = _gb(int(mem.strip()))
        cpu = run(["sysctl", "-n", "machdep.cpu.brand_string"])
        hw.cpu = cpu.strip() if cpu else None
        displays = run(["system_profiler", "SPDisplaysDataType", "-json"])
        if displays:
            hw.gpus = parse_system_profiler(displays, hw.ram_gb)
    elif os_name == "Linux":
        meminfo = read("/proc/meminfo")
        hw.ram_gb = parse_meminfo(meminfo) if meminfo else None
        cpuinfo = read("/proc/cpuinfo") or ""
        match = re.search(r"^model name\s*:\s*(.+)$", cpuinfo, re.MULTILINE)
        hw.cpu = match.group(1).strip() if match else None
        nvidia = run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total",
                "--format=csv,noheader,nounits",
            ]
        )
        if nvidia:
            hw.gpus.extend(parse_nvidia_smi(nvidia))
        rocm = run(["rocm-smi", "--showproductname", "--showmeminfo", "vram", "--json"])
        if rocm:
            hw.gpus.extend(parse_rocm_smi(rocm))
        hw.in_container = _in_container()

    if hw.ram_gb is None:
        try:
            import psutil  # type: ignore[import-untyped]

            hw.ram_gb = _gb(psutil.virtual_memory().total)
        except Exception:
            hw.notes.append("Total memory could not be read.")
    try:
        hw.free_disk_gb = _gb(shutil.disk_usage(Path.home()).free)
    except OSError:
        hw.notes.append("Free disk space could not be read.")
    if hw.in_container:
        hw.notes.append(
            "This runs inside a container: the memory and GPU shown are the "
            "container's, not the computer's. Ask the user how much memory "
            "their computer has."
        )
    return hw


def describe(hw: Hardware) -> str:
    """One or two plain sentences about ``hw``."""
    os_label = {"Darwin": "macOS", "Linux": "Linux", "Windows": "Windows"}.get(
        hw.os, hw.os
    )
    parts = [f"This computer: {os_label}"]
    if hw.cpu:
        parts.append(f"{hw.cpu} ({hw.arch})")
    else:
        parts.append(hw.arch)
    if hw.ram_gb:
        shared = " shared with the GPU" if hw.unified_memory else ""
        parts.append(f"{hw.ram_gb:g} GB memory{shared}")
    for gpu in hw.gpus:
        if gpu.kind == "discrete":
            vram = f" with {gpu.vram_gb:g} GB of video memory" if gpu.vram_gb else ""
            parts.append(f"GPU {gpu.name}{vram}")
    if hw.free_disk_gb is not None:
        parts.append(f"{hw.free_disk_gb:g} GB free disk")
    text = ", ".join(parts) + "."
    if hw.notes:
        text += " " + " ".join(hw.notes)
    return text


__all__ = ["GPU", "Hardware", "describe", "detect", "run_command"]
