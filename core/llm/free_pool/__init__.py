"""Dynamic free-model pool (MT-941).

Phase split (per the design spec ``docs/superpowers/specs/
2026-04-30-free-model-pool-design.md``):

* Phase 1 (Agent X) — pure helpers ``probe.py`` / ``discover.py`` /
  ``rank.py``.
* Phase 2 (this PR) — ``runtime.get_free_chain``: reads the worker's
  Redis output, falls back to the MT-939 hardcoded chain on any
  failure mode (Redis unreachable / key missing / corrupt JSON / too
  few qualified slugs).
* Phase 3 (Agent X) — ``core/maintenance/free_pool_worker.py``
  apscheduler job that populates the Redis cache.

The runtime is the only seam in the package the rest of the codebase
imports — every consumer (auto-profile extractor, free-tier scoring,
archetype classifier) calls :func:`runtime.get_free_chain` and
threads the result into ``OpenRouterBackend``.
"""
