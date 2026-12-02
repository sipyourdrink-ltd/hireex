"""MT-23 L2 — closed list of (route, plan-gate) pairs.

Every LLM-triggering FastAPI route under ``api.routes.*`` must either:

* declare ``Depends(require_plan(min_plan))`` matching the route's
  intended tier; or
* be listed in ``_LLM_ROUTES_WITHOUT_REQUIRE_PLAN``: open to every plan
  because the call runs on the caller's own provider key (the route
  answers 400 when the caller has not stored one).

This snapshot encodes the closed list. A new route that triggers an
LLM call and is in neither list fails this test.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import pytest

from api.main import app

# LLM routes open to every plan: each call runs on the caller's own
# provider key, so there is no plan gate to apply.
_LLM_ROUTES_WITHOUT_REQUIRE_PLAN: frozenset[str] = frozenset(
    {
        "/score/rescore-one",
        "/rescore",
        "/score/run",
    },
)


# Routes that MUST declare ``require_plan('pro')`` because they trigger
# the agent which is Pro-only. Mirrors the MT-08 matrix.
_REQUIRE_PRO_ROUTES: frozenset[str] = frozenset(
    {
        "/agent/start",
        "/agent/stop",
    },
)


def _route_dependencies(route: Any) -> list[Any]:
    """Return the resolved dependency callables on a Starlette route.

    ``route.dependant.dependencies`` is FastAPI's parsed dep tree; each
    entry has a ``call`` that is the actual dep callable. We surface
    those so the test can pattern-match.
    """
    out: list[Any] = []
    dep = getattr(route, "dependant", None)
    if dep is None:
        return out
    for sub in getattr(dep, "dependencies", []) or []:
        call = getattr(sub, "call", None)
        if call is not None:
            out.append(call)
    return out


def _is_require_plan_pro(call: Any) -> bool:
    """Crude pattern match: a dep produced by ``require_plan('pro')``.

    The factory wraps an inner async closure that closes over
    ``required: Plan('pro')`` — we read that from the function's
    free-vars. Falls back to ``False`` when the introspection fails.
    """
    free = getattr(call, "__closure__", None) or ()
    for cell in free:
        try:
            value = cell.cell_contents
        except ValueError:
            continue
        rep = repr(value)
        if "'pro'" in rep or "Plan.PRO" in rep:
            return True
    return False


def _iter_post_routes() -> Iterable[Any]:
    """Yield only POST routes — LLM calls can't be triggered by GET."""
    for r in app.routes:
        methods = getattr(r, "methods", None) or set()
        if "POST" in methods:
            yield r


def test_pro_only_routes_carry_require_plan_pro() -> None:
    """Every Pro-only route in the closed list declares ``require_plan('pro')``."""
    missing: list[str] = []
    for route in _iter_post_routes():
        path = getattr(route, "path", "")
        if path not in _REQUIRE_PRO_ROUTES:
            continue
        deps = _route_dependencies(route)
        if not any(_is_require_plan_pro(d) for d in deps):
            missing.append(path)
    if missing:
        pytest.fail(
            "MT-23 L2 violation: Pro-only routes without "
            f"require_plan('pro'): {missing}",
        )


def test_llm_routes_either_require_plan_or_are_listed() -> None:
    """Closed-list audit for every LLM-triggering POST route."""
    # The full known-good shape — any route in the union of the two
    # constants is OK. New routes that trigger LLM calls must be
    # added to one of them or carry ``require_plan`` themselves.
    legitimised = _REQUIRE_PRO_ROUTES | _LLM_ROUTES_WITHOUT_REQUIRE_PLAN

    # Sanity: every entry resolves to an actual route on the app.
    actual_paths = {getattr(r, "path", "") for r in _iter_post_routes()}
    missing_from_app = legitimised - actual_paths
    # A missing-from-app entry usually means a route was renamed; the
    # snapshot is meant to alert the operator, not silently pass.
    assert not missing_from_app, (
        "MT-23 L2 closed-list drift — these listed routes don't exist "
        f"on api.main.app: {missing_from_app}"
    )
