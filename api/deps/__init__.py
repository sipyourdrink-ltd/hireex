"""FastAPI dependency injectables for the HireEx API.

Modules under ``api/deps`` host typed ``Depends``-targets that the
routers compose. Auth (``api.deps.auth``) is the first inhabitant —
MT-03 lands ``per_user_db``, MT-08 fills ``require_plan`` with real
billing-account joins.
"""
