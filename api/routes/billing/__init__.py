"""MT-947 Phase 2 — billing route package.

Phase 2 introduces a sub-package alongside the legacy
``api/routes/billing.py`` module. Python's import resolver prefers the
package when both names exist — to keep ``from api.routes.billing
import router`` working for the existing checkout/portal callers
(``api/main.py`` + integration tests), this ``__init__`` loads the
legacy module file directly via :mod:`importlib.util` and re-exports
its ``router`` (the LS checkout/portal surface).

Phase 4 will fold the legacy module's contents into the package
properly. Until then this shim keeps the public import path stable
while the new ``webhook`` submodule lives at the spec-mandated path.

Exposed symbols:

* ``router`` — the LEGACY checkout/portal router from
  ``api/routes/billing.py`` (re-loaded on first import).
* ``webhook_router`` — the NEW provider-agnostic webhook router from
  :mod:`api.routes.billing.webhook`.
"""

from __future__ import annotations

import importlib.util as _importlib_util
from pathlib import Path as _Path
import sys as _sys

# Re-export the new webhook router (spec scope).
from api.routes.billing.webhook import router as webhook_router

# Re-export the legacy router so existing callers keep working. The
# package shadow on ``api.routes.billing`` would otherwise hide the
# legacy module file, breaking
# ``from api.routes.billing import router`` and
# ``from api.routes import billing; billing.router``.
_legacy_path = _Path(__file__).resolve().parent.parent / "billing.py"
_legacy_module_name = "api.routes._billing_legacy"

if _legacy_module_name not in _sys.modules:
    _spec = _importlib_util.spec_from_file_location(
        _legacy_module_name, str(_legacy_path),
    )
    if _spec is None or _spec.loader is None:
        # Defensive: package layout drift shouldn't surface as an
        # ImportError storm at app boot. Re-raise loudly so the operator
        # sees the breakage immediately.
        raise ImportError(
            f"Cannot locate legacy billing module at {_legacy_path}",
        )
    _legacy = _importlib_util.module_from_spec(_spec)
    _sys.modules[_legacy_module_name] = _legacy
    try:
        _spec.loader.exec_module(_legacy)
    except BaseException:
        # Drop the half-initialised module so a later import re-raises
        # the real error instead of "module has no attribute 'router'".
        _sys.modules.pop(_legacy_module_name, None)
        raise
else:
    _legacy = _sys.modules[_legacy_module_name]

# The legacy module exports ``router`` (the checkout/portal APIRouter)
# — surface it under the package's namespace.
router = _legacy.router

__all__ = ["router", "webhook_router"]
