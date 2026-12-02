"""
Core utilities for HireEx Rebirth.
"""

from .dedup import generate_job_id
from .logger import logger

__all__ = ["generate_job_id", "logger"]
