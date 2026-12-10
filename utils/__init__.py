"""Top-level compatibility wrapper.

Legacy code expects `import utils.*`. We forward these imports to
`core.utils.*` modules to avoid mass refactoring.
"""

import importlib
import sys
import types

# Export sub-package `logger` that mirrors `core.utils.logger`
_core_logger = importlib.import_module("core.utils.logger")

logger_pkg = types.ModuleType("utils.logger")
logger_pkg.__dict__.update(_core_logger.__dict__)
sys.modules["utils.logger"] = logger_pkg
sys.modules["utils.logger.logger"] = _core_logger

# Re-export common names
# Import and re-export models for GUI compatibility
from core.db.models import JobListing
from core.utils.logger import logger

# Create a models module for compatibility
models_pkg = types.ModuleType("utils.models")
models_pkg.JobListing = JobListing
sys.modules["utils.models"] = models_pkg

__all__ = ["JobListing", "logger"]
