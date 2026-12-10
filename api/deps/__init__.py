"""FastAPI dependency injectables for the HireEx API.

Modules under ``api/deps`` host typed ``Depends``-targets that the
routers compose: auth (``api.deps.auth``) and the per-user daily
counters (``api.deps.limits``).
"""
