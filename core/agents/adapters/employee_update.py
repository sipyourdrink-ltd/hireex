"""Employee-update signal adapter (§4.1 — strength 0.45).

Consumes public "I joined $company" posts from LinkedIn guest feeds. The
guest surface is unreliable in v1 (unauth'd LinkedIn blocks most
endpoints), so this adapter registers with ``not_implemented=True`` by
default — the coordinator (A-14) logs ``signal_channel_unavailable``
once per boot and skips the channel. A future ticket can flip the flag
off and wire the real fetch. ``source_channel='employee_update'``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar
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


@register_signal_source
class EmployeeUpdateSignalAdapter:
    """Employee-update adapter (blueprint §4.1, strength 0.45).

    Default instance is ``not_implemented=True``; the registry skips it
    in :func:`get_enabled_signal_adapters`. A caller that has a working
    guest-profile endpoint can construct the adapter with
    ``not_implemented=False`` + a concrete ``profile_url`` and the
    ``fetch`` body will run.
    """

    kind: ClassVar[str] = "employee_update"
    poll_freq_seconds: ClassVar[int] = 86_400
    signal_strength_default: ClassVar[float] = 0.45
    enabled: ClassVar[bool] = True

    def __init__(
        self,
        *,
        profile_urls: tuple[str, ...] = (),
        not_implemented: bool = True,
    ) -> None:
        """Bind the adapter to optional ``profile_urls`` + availability flag.

        ``not_implemented=True`` is the v1 default because LinkedIn
        guest endpoints are rate-limited and challenge-gated. The
        registry skips the adapter when the flag is true.
        """
        self._profile_urls = tuple(profile_urls)
        self.not_implemented = not_implemented or not profile_urls

    async def fetch(self, state: GraphState) -> list[SignalDTO]:
        """Fetch each configured profile URL; parse "joined" posts."""
        if self.not_implemented:
            return []
        cursor = await state.get_last_fired_ts(self.kind)
        out: list[SignalDTO] = []

        async with httpx.AsyncClient(
            timeout=_TIMEOUT,
            headers=default_headers(
                {"Accept": "text/html,application/xhtml+xml;q=0.9"},
            ),
            follow_redirects=True,
        ) as client:
            for url in self._profile_urls:
                signals = await self._fetch_one(client, state, url, cursor)
                for sig in signals:
                    if await state.signal_exists(
                        url=sig.url,
                        raw_text=sig.raw_text,
                    ):
                        continue
                    out.append(sig)

        if out and agent_signals_consumed_total is not None:
            agent_signals_consumed_total.labels(channel=self.kind).inc(len(out))
        return out

    async def _fetch_one(
        self,
        client: httpx.AsyncClient,
        state: GraphState,
        url: str,
        cursor: datetime | None,
    ) -> list[SignalDTO]:
        """Minimal scrape — one signal per profile when reachable."""
        host = urlparse(url).netloc or "unknown"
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
        now = datetime.now(tz=UTC)
        if cursor is not None and cursor > now:
            return []
        text = resp.text[:4000] if resp.text else ""
        if not text:
            return []
        return [
            SignalDTO(
                uuid=uuid4(),
                source_channel=self.kind,
                raw_text=text,
                url=url,
                entity_mentions=[],
                signal_strength=self.signal_strength_default,
                observed_ts=now,
                metadata={"profile_url": url},
            ),
        ]


__all__ = ("EmployeeUpdateSignalAdapter",)
