"""LLM probes (§7 — cached, bounded LLM calls).

Two kinds ship in v1: ``classify_signal`` and ``relevance_gate``,
plus a one-shot ``boot_decomposition`` used by the coordinator at
start-up. This package exports :class:`Probe` so
downstream modules can type against the ABC without reaching into the
submodule.
"""

from __future__ import annotations

from core.agents.probes.base import Probe

__all__ = ("Probe",)
