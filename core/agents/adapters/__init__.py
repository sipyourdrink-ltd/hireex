"""Signal-source adapters (§4 channels).

Each concrete adapter (``funding_rss.py``, ``hn_who_hiring.py``, etc.)
implements :class:`SignalSourceAdapter` and registers itself via the
decorator in :mod:`core.agents.adapters.registry`. This module
re-exports the protocol so downstream code can write
``from core.agents.adapters import SignalSourceAdapter``.
"""

from __future__ import annotations

from core.agents.adapters.base import SignalSourceAdapter

__all__ = ("SignalSourceAdapter",)
