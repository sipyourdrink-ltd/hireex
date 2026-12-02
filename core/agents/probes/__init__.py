"""LLM probes (§7 — cached, bounded LLM calls).

Three kinds ship in v1: ``extract_custom_html``, ``classify_signal``,
``relevance_gate``, plus a one-shot ``boot_decomposition`` used by the
coordinator at start-up. This package exports :class:`Probe` so
downstream modules can type against the ABC without reaching into the
submodule.
"""

from __future__ import annotations

from core.agents.probes.base import Probe

__all__ = ("Probe",)
