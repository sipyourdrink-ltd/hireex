"""Adapter package — auto-imports every concrete adapter sub-module.

The act of importing a sub-module triggers the
:meth:`core.billing.processors.base.PaymentProcessor.__init_subclass__`
hook in :mod:`core.billing.processors.registry`, which adds the class
to ``REGISTRY``. Listing the modules here keeps the registry
single-source-of-truth: drop a file in this package + add it to the
import list and ``registry.get(slug)`` finds it.

The order is alphabetical by slug for stable test parametrisation.
"""

from __future__ import annotations

# Side-effect imports — keeping these inside the package (rather than
# in ``processors/__init__.py``) means a module that pulls in the
# contract (``base``) does NOT pay the cost of importing every adapter
# (LS pulls httpx + sqlalchemy + sqlmodel transitively).
from core.billing.processors.adapters import (  # noqa: F401 — registration
    lemonsqueezy,
    manual,
)

__all__: list[str] = []
