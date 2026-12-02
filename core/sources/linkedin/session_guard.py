"""Session warm-up + quiet-hours guard for LinkedIn calls.

Ported from ``cloned/linkedin-cli/.../write/executor.py:234-251`` (warm-up +
jitter) and ``.../write/guards.py:30-48`` (quiet-hours window). Callers decide
whether to block or skip when :class:`QuietHoursError` is raised. See T-301.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, time as clock_time
import random
import re
from typing import Any, Final

import httpx

QUIET_HOURS_PATTERN: Final[str] = r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$"
_QUIET_HOURS_RE = re.compile(QUIET_HOURS_PATTERN)
WARM_UP_URL: Final[str] = "https://www.linkedin.com/voyager/api/me"
_JITTER_MIN: Final[float] = 2.0
_JITTER_MAX: Final[float] = 5.0


class SessionGuardError(RuntimeError):
    """Warm-up request did not return HTTP 200."""


class QuietHoursError(RuntimeError):
    """Current wall-clock time falls inside the configured quiet window."""


def _parse_window(window: str) -> tuple[clock_time, clock_time]:
    match = _QUIET_HOURS_RE.match(window.strip())
    if not match:
        raise ValueError(f"Invalid quiet-hours window: {window!r}")
    sh, sm, eh, em = (int(g) for g in match.groups())
    return clock_time(sh, sm), clock_time(eh, em)


def in_quiet_hours(now: datetime | None, window: str | None) -> bool:
    """Return True when ``now.time()`` is inside ``window``.

    ``window`` is ``"HH:MM-HH:MM"``; a ``start > end`` window spans midnight
    (e.g. ``"22:00-07:00"``). Empty or malformed windows return False.
    """
    if not window:
        return False
    try:
        start, end = _parse_window(window)
    except ValueError:
        return False
    current = (
        (now or datetime.now().astimezone())
        .time()
        .replace(
            second=0,
            microsecond=0,
        )
    )
    if start <= end:
        return start <= current < end
    return current >= start or current < end


async def warm_up(
    session: Any,
    http_client: httpx.AsyncClient,
    *,
    url: str = WARM_UP_URL,
) -> None:
    """Ping ``/voyager/api/me`` and sleep 2-5 s to mimic human pacing.

    ``session`` is forwarded (headers + cookies) but not introspected. Raises
    :class:`SessionGuardError` if the response is not HTTP 200.
    """
    kwargs: dict[str, Any] = {}
    for attr in ("headers", "cookies"):
        value = getattr(session, attr, None)
        if value is not None:
            kwargs[attr] = value
    response = await http_client.get(url, **kwargs)
    if response.status_code != 200:
        raise SessionGuardError(f"warm_up({url}) returned HTTP {response.status_code}")
    await asyncio.sleep(random.uniform(_JITTER_MIN, _JITTER_MAX))
