"""GitHub-contributor signal adapter (§4.1 — strength 0.50).

Polls ``/orgs/{org}/members`` (GitHub REST v3) for each watched org and
emits one signal per member whose bio mentions a hiring cue. An unauth
call gets 60 req/h; an optional ``ghp_`` token bumps that to 5000 req/h.
``source_channel='github_contributor'``.
"""

from __future__ import annotations

from datetime import UTC, datetime
import re
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import structlog

from core.agents.adapters._http import (
    audit_fetch_failure,
    default_headers,
    http_get,
)
from core.agents.adapters.registry import register_signal_source
from core.agents.metrics import agent_signals_consumed_total
from core.agents.schemas import SignalDTO

if TYPE_CHECKING:
    from core.agents.state import GraphState

log = structlog.get_logger(__name__)

_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
_API_BASE = "https://api.github.com"

# Cheap heuristic — any mention of "hiring" or "open role" etc. in a
# public bio triggers a signal. Downstream A-10 filters further.
_HIRING_MARKERS = re.compile(
    r"\b(hiring|open\s+role|we'?re\s+hiring|recruit|career[s]?)\b",
    re.IGNORECASE,
)


@register_signal_source
class GithubContributorSignalAdapter:
    """GitHub-contributor activity adapter (blueprint §4.1, strength 0.50)."""

    kind: ClassVar[str] = "github_contributor"
    poll_freq_seconds: ClassVar[int] = 7 * 86_400
    signal_strength_default: ClassVar[float] = 0.50
    enabled: ClassVar[bool] = True

    def __init__(
        self,
        *,
        orgs: tuple[str, ...] = (),
        token: str = "",
    ) -> None:
        """Bind to ``orgs`` and optional ``token`` (``ghp_`` style)."""
        self._orgs = tuple(orgs)
        self._token = token

    async def fetch(self, state: GraphState) -> list[SignalDTO]:
        """Fetch members for each watched org; emit hiring-cue bios."""
        if not self._orgs:
            return []
        cursor = await state.get_last_fired_ts(self.kind)
        extra: dict[str, str] = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token:
            extra["Authorization"] = f"Bearer {self._token}"
        headers = default_headers(extra)

        out: list[SignalDTO] = []
        async with httpx.AsyncClient(
            timeout=_TIMEOUT,
            headers=headers,
            follow_redirects=True,
        ) as client:
            for org in self._orgs:
                out.extend(await self._fetch_org(client, state, org, cursor))

        unique: list[SignalDTO] = []
        for sig in out:
            if await state.signal_exists(url=sig.url, raw_text=sig.raw_text):
                continue
            unique.append(sig)

        if unique and agent_signals_consumed_total is not None:
            agent_signals_consumed_total.labels(channel=self.kind).inc(
                len(unique),
            )
        return unique

    async def _fetch_org(
        self,
        client: httpx.AsyncClient,
        state: GraphState,
        org: str,
        cursor: datetime | None,
    ) -> list[SignalDTO]:
        """Fetch ``/orgs/{org}/members`` then each user's bio."""
        url = f"{_API_BASE}/orgs/{org}/members"
        host = urlparse(url).netloc or "api.github.com"
        resp = await http_get(client, url, state=state, host=host)
        if resp is None or resp.status_code >= 400:
            status = resp.status_code if resp is not None else 0
            await audit_fetch_failure(
                state,
                channel=self.kind,
                status=status,
                url=url,
            )
            return []
        try:
            members = resp.json()
        except ValueError:
            return []
        if not isinstance(members, list):
            return []

        out: list[SignalDTO] = []
        now = datetime.now(tz=UTC)
        if cursor is not None and cursor > now:
            return []
        for member in members:
            if not isinstance(member, dict):
                continue
            login = member.get("login")
            if not isinstance(login, str):
                continue
            bio = await self._fetch_bio(client, state, login, host)
            if bio is None or not _HIRING_MARKERS.search(bio):
                continue
            profile_url = member.get("html_url") or (f"https://github.com/{login}")
            out.append(
                SignalDTO(
                    uuid=uuid4(),
                    source_channel=self.kind,
                    raw_text=f"{login} @ {org}: {bio}"[:4000],
                    url=profile_url,
                    entity_mentions=[
                        {"kind": "handle", "name": login},
                        {"kind": "company", "name": org},
                    ],
                    signal_strength=self.signal_strength_default,
                    observed_ts=now,
                    metadata={"org": org},
                ),
            )
        return out

    async def _fetch_bio(
        self,
        client: httpx.AsyncClient,
        state: GraphState,
        login: str,
        host: str,
    ) -> str | None:
        """Fetch ``/users/{login}`` and return the bio string or ``None``."""
        url = f"{_API_BASE}/users/{login}"
        resp = await http_get(client, url, state=state, host=host)
        if resp is None or resp.status_code >= 400:
            return None
        try:
            payload: dict[str, Any] = resp.json()
        except ValueError:
            return None
        bio = payload.get("bio")
        return bio if isinstance(bio, str) else None


__all__ = ("GithubContributorSignalAdapter",)
