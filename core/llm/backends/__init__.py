"""Pluggable scoring backends.

A :class:`ScoringBackend` sends a prompt to some LLM-shaped service and
returns a pydantic model parsed from the structured response.
Implementations keep their own retry / timeout / credential handling;
``JobScorer`` and ``LLMPrefilter`` stay backend-agnostic.

See ADR-003 for the rationale behind using ``typing.Protocol`` here
instead of an abstract base class.
"""

from __future__ import annotations

from typing import Protocol, TypeVar

from pydantic import BaseModel

M = TypeVar("M", bound=BaseModel)


class ScoringBackend(Protocol):
    """Transport protocol for structured LLM scoring calls."""

    async def complete(self, *, prompt: str, response_model: type[M]) -> M:
        """Send ``prompt``; return a validated ``response_model`` instance."""
        ...


__all__ = ["ScoringBackend"]
