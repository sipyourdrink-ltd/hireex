"""CLI-agent scoring backend (stub).

Reserved for a future integration that dispatches scoring to a local
coding-agent CLI (Claude CLI, Codex, Gemini CLI, Qwen CLI).
Implementation deferred until there is a concrete need.

The ``ScoringBackend`` seam exists so this can slot in without touching
``JobScorer`` or ``flows/score.py``.
"""

from __future__ import annotations

from pydantic import BaseModel

from core.llm.backends import ScoringBackend  # noqa: F401  (seam documentation)


class CLIAgentBackend:
    """Placeholder ``ScoringBackend`` for a future CLI-coding-agent integration."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError(
            "CLI-agent scoring backend is not implemented. "
            "Use OpenRouterBackend instead.",
        )

    async def complete(
        self, *, prompt: str, response_model: type[BaseModel]
    ) -> BaseModel:
        raise NotImplementedError
