"""HireEx job-source package.

Re-exports the core interface and registry helpers, and triggers lazy
import of every provider module so ``@register_source`` fires at
package-load time.
"""

from __future__ import annotations

from importlib import import_module
import logging

from core.sources.base import SourceAdapter
from core.sources.registry import (
    all_sources,
    describe_sources,
    get_enabled_adapters,
    get_enabled_names,
    register_source,
)

__all__ = [
    "SourceAdapter",
    "all_sources",
    "describe_sources",
    "get_enabled_adapters",
    "get_enabled_names",
    "register_source",
]

_log = logging.getLogger(__name__)

# Auto-import provider adapter modules so their ``@register_source``
# runs. Kept lazy / optional so a provider that fails to import (e.g.
# missing extras dep) does not break the rest of the registry.
for _mod in (
    "core.sources.linkedin.adapter",
    "core.sources.jobspy.adapter",
    "core.sources.ats_direct.adapter",
    "core.sources.remote_rss.adapter",
):
    try:
        import_module(_mod)
    except ImportError as _exc:
        _log.debug("source provider %s not available: %s", _mod, _exc)
