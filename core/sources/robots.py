"""robots.txt check for every source host (review round 2, compliance C-1).

Before a source fetches a URL it asks :func:`ensure_allowed`. The host's
``robots.txt`` is fetched once per origin with the honest ``HireEx/<version>``
User-Agent and cached. A rule that disallows the endpoint path for HireEx
means the source is unavailable, exactly like a 403 or 429: the run stops
for that source, says so, and nothing is retried another way.

What a robots.txt fetch result means (RFC 9309, read conservatively):

=====================================  ========================  ==========
robots.txt answer                      decision                  cached for
=====================================  ========================  ==========
2xx                                    parse and apply the rules  24 h
404 / 410 / other 4xx                  no rules: allowed          24 h
401 / 403 / 429                        unavailable (refusal)      1 h
5xx, timeout, network or parse error   unavailable                10 min
=====================================  ========================  ==========

A source therefore never fetches a host whose robots.txt it could not read;
it tries again after the short cache period.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import time
from typing import Final
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from core.sources.base import SourceUnavailable
from core.utils.user_agent import user_agent

logger = logging.getLogger(__name__)

#: Product token matched against ``User-agent:`` lines.
ROBOTS_AGENT: Final = "HireEx"
TTL_OK_S: Final = 24 * 3600
TTL_REFUSED_S: Final = 3600
TTL_ERROR_S: Final = 600
_TIMEOUT: Final = httpx.Timeout(10.0, connect=5.0)
_REFUSED: Final = frozenset({401, 403, 429})


class RobotsDisallowed(SourceUnavailable):
    """robots.txt disallows the URL, or could not be read, for this run."""

    def __init__(self, source: str, url: str, reason: str) -> None:
        Exception.__init__(self, f"{source} is unavailable: robots.txt {reason}")
        self.source = source
        self.status = 0
        self.url = url
        self.reason = reason


@dataclass(frozen=True)
class _Entry:
    expires: float
    parser: RobotFileParser | None  # None: nothing allowed (see table)
    reason: str = ""


_CACHE: dict[str, _Entry] = {}


def clear_cache() -> None:
    """Forget every cached robots.txt (tests, operator reload)."""
    _CACHE.clear()


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


async def _fetch(client: httpx.AsyncClient, origin: str) -> _Entry:
    now = time.monotonic()
    try:
        resp = await client.get(
            f"{origin}/robots.txt",
            headers={"User-Agent": user_agent()},
            timeout=_TIMEOUT,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        return _Entry(
            now + TTL_ERROR_S, None, f"could not be fetched ({type(exc).__name__})"
        )
    status = resp.status_code
    if status in _REFUSED:
        return _Entry(now + TTL_REFUSED_S, None, f"answered HTTP {status}")
    if status >= 500:
        return _Entry(now + TTL_ERROR_S, None, f"answered HTTP {status}")
    parser = RobotFileParser()
    if 200 <= status < 300:
        try:
            parser.parse(resp.text.splitlines())
        except Exception:
            return _Entry(now + TTL_ERROR_S, None, "could not be parsed")
    else:
        parser.parse([])  # no robots.txt: no rules
    return _Entry(now + TTL_OK_S, parser)


async def ensure_allowed(client: httpx.AsyncClient, url: str, source: str) -> None:
    """Raise :class:`RobotsDisallowed` unless robots.txt lets HireEx fetch ``url``."""
    origin = _origin(url)
    entry = _CACHE.get(origin)
    if entry is None or entry.expires <= time.monotonic():
        entry = await _fetch(client, origin)
        _CACHE[origin] = entry
    if entry.parser is None:
        logger.warning(
            "source.robots_unavailable source=%s reason=%s", source, entry.reason
        )
        raise RobotsDisallowed(source, url, entry.reason)
    if not entry.parser.can_fetch(ROBOTS_AGENT, url):
        logger.warning(
            "source.robots_disallowed source=%s path=%s", source, urlsplit(url).path
        )
        raise RobotsDisallowed(source, url, "disallows this path")


__all__ = [
    "ROBOTS_AGENT",
    "TTL_ERROR_S",
    "TTL_OK_S",
    "TTL_REFUSED_S",
    "RobotsDisallowed",
    "clear_cache",
    "ensure_allowed",
]
