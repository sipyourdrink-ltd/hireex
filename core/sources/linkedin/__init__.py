"""
LinkedIn source adapter module.
"""

import logging
import os
from typing import Dict, Type

from core.sources.base import SourceAdapter
from core.sources.linkedin.api import LinkedInAdapter as RealLinkedInAdapter
from core.sources.linkedin.challenges import (
    LinkedInChallengeError,
    detect_challenge_from_url_or_body,
)
from core.sources.linkedin.mock_adapter import MockLinkedInAdapter
from core.sources.linkedin.rate_limiter import AsyncTokenBucket
from core.sources.linkedin.retry_ladder import (
    SCHEDULE,
    MaxRetriesExceeded,
    RetryLadder,
)
from core.sources.linkedin.session import LinkedInSession, LinkedInSessionError
from core.sources.linkedin.session_guard import (
    QUIET_HOURS_PATTERN,
    QuietHoursError,
    SessionGuardError,
    in_quiet_hours,
    warm_up,
)

logger = logging.getLogger(__name__)

# Use mock adapter if environment variable is set
USE_MOCK = os.environ.get("HIREEX_USE_MOCK_LINKEDIN", "").lower() in (
    "true",
    "1",
    "yes",
)

# Export the appropriate adapter
if USE_MOCK:
    logger.info("Using mock LinkedIn adapter")
    LinkedInAdapter = MockLinkedInAdapter
else:
    logger.info("Using real LinkedIn adapter")
    LinkedInAdapter = RealLinkedInAdapter

__all__ = [
    "QUIET_HOURS_PATTERN",
    "SCHEDULE",
    "AsyncTokenBucket",
    "LinkedInAdapter",
    "LinkedInChallengeError",
    "LinkedInSession",
    "LinkedInSessionError",
    "MaxRetriesExceeded",
    "QuietHoursError",
    "RetryLadder",
    "SessionGuardError",
    "detect_challenge_from_url_or_body",
    "in_quiet_hours",
    "warm_up",
]
