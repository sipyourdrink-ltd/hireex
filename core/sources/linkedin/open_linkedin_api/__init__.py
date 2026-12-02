"""
linkedin-api
"""

## Add module alias to support absolute imports BEFORE other imports
import sys as _sys

_sys.modules.setdefault("open_linkedin_api", _sys.modules[__name__])

from .linkedin import Linkedin

__all__ = ["Linkedin"]
