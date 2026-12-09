"""Signal-source adapter protocol (A-03 scaffold).

Defines the one Protocol every §4 signal channel implements. ADR-003
says: Protocol when a single v1 implementation is planned and the
shape is stable; ABC when the class hierarchy is the real unit of
abstraction. Multiple sibling adapters exist here but none of them
need behaviour inheritance, so Protocol is the right call.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Protocol, runtime_checkable

if TYPE_CHECKING:
    from core.agents.schemas import SignalDTO
    from core.agents.state import GraphState


@runtime_checkable
class SignalSourceAdapter(Protocol):
    """One channel from §4 (YC batch, funding RSS, HN, etc.)."""

    kind: ClassVar[str]
    poll_freq_seconds: ClassVar[int]
    signal_strength_default: ClassVar[float]
    enabled: ClassVar[bool]

    async def fetch(self, state: GraphState) -> list[SignalDTO]:
        """Fetch a batch of raw signals. Impl per-adapter."""
        ...


__all__ = ("SignalSourceAdapter",)
