"""Public surface for the autonomous-discovery agent.

**Intentionally empty of eager imports.**

``core/agents/`` sits at the foot of the dependency graph: the top-level
``core.config`` module imports ``AgentConfig`` from ``core.agents.config`` so
every part of HireEx (DB engine, LLM backends, ingest flows, API routes)
ultimately loads this package. Some sibling modules in this package in turn
depend on ``core.config`` (via ``core.llm.backends.openrouter`` or
``core.db.engine``), which creates an import cycle the moment this file
eagerly re-exports anything beyond pure pydantic schemas.

Callers import concrete symbols from submodules directly — e.g.
``from core.agents.coordinator import Coordinator``,
``from core.agents.scheduler import PriorityScheduler``,
``from core.agents.config import AgentConfig``. The submodule paths are
stable; keeping a flat ``from core.agents import X`` surface is not worth
fighting the cycle.
"""

__all__: list[str] = []
