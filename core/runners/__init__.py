"""Runner processes (RQ worker + maintenance scheduler bootstrap).

The runtime contract is owned by MT-11 (RQ worker lifecycle). MT-13
extends the same process to host the in-process maintenance scheduler
so we don't pay for a second container just to run cron.
"""

from __future__ import annotations

__all__ = ()
