"""Optional local-only client for the reviewed public vacancy catalog.

No candidate data, URL fetching, implicit service discovery or fallback provider.
A cached answer is not valid past its earliest source expiry. Unavailable
and unrecognized are distinct from a confirmed closed vacancy.
"""
from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

_KEY = re.compile(r"job_[0-9a-f]{64}")
_MAX_BODY = 256 * 1024


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class PublicFields(_Strict):
    hiring_region: str | None
    work_mode: Literal["remote", "hybrid", "onsite"] | None
    title: str | None


class PublicSource(_Strict):
    url: str
    kind: Literal["employer", "ats", "syndicated"]
    lineage: str
    observed_at: str
    expires_at: str
    fresh: bool


class PublicJob(_Strict):
    recognized: bool
    synthetic: bool
    canonical_url: str | None
    fingerprint: str | None
    catalog_revision: int = Field(ge=0, lt=2**53)
    job_revision: int | None = Field(ge=1, lt=2**53)
    evaluated_at: str
    status: Literal["open", "closed", "unknown"]
    fields: PublicFields
    provenance: dict[str, list[str]]
    conflicts: dict[str, list[str]]
    next_expiry: str | None
    sources: list[PublicSource]


def _stamp(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _public_url(value: str) -> bool:
    try:
        u = urlsplit(value)
        return (
            u.scheme == "https" and bool(u.hostname) and u.username is None
            and u.password is None and u.port in (None, 443)
            and not u.fragment and not any(ord(c) <= 32 for c in value)
        )
    except ValueError:
        return False


@dataclass(frozen=True)
class CheckResult:
    state: Literal["checked", "unknown", "disabled", "unavailable"]
    job: PublicJob | None = None
    previous_revision: int | None = None
    revision_reset: bool = False


def validate_snapshot(job: PublicJob, fingerprint: str, now: datetime) -> datetime | None:
    """Shared validation for the async client and the offline command."""
    evaluated = _stamp(job.evaluated_at)
    if evaluated > now + timedelta(seconds=5):
        raise ValueError("future catalog evaluation")
    expiry = _stamp(job.next_expiry) if job.next_expiry else None
    if job.recognized:
        if (
            job.fingerprint != fingerprint or job.canonical_url is None
            or not _public_url(job.canonical_url)
            or "job_" + hashlib.sha256(job.canonical_url.encode()).hexdigest()
            != fingerprint or job.job_revision is None
            or job.job_revision > job.catalog_revision
        ):
            raise ValueError("catalog identity mismatch")
    elif (
        job.fingerprint is not None or job.canonical_url is not None
        or job.job_revision is not None or job.status != "unknown"
        or any(job.fields.model_dump().values()) or job.sources
        or any(job.provenance.values()) or job.conflicts or expiry is not None
    ):
        raise ValueError("unknown job contains facts")
    for source in job.sources:
        start, end = _stamp(source.observed_at), _stamp(source.expires_at)
        if (
            not _public_url(source.url) or not _public_url(source.lineage)
            or end <= start or source.fresh != (start <= evaluated < end)
        ):
            raise ValueError("invalid source metadata")
    if expiry is not None and expiry <= now:
        raise ValueError("catalog response already expired")
    fresh_expiries = [
        _stamp(s.expires_at) for s in job.sources if s.fresh
    ]
    if expiry != min(fresh_expiries, default=None):
        raise ValueError("catalog expiry mismatch")
    sources = {s.url: s for s in job.sources}
    if len(sources) != len(job.sources) or len(sources) > 32:
        raise ValueError("invalid source count")
    fields = {"status": job.status, **job.fields.model_dump()}
    if (
        not job.provenance.keys() <= fields.keys()
        or not job.conflicts.keys() <= fields.keys()
    ):
        raise ValueError("unrecognized public fact")
    for field, value in fields.items():
        refs = job.provenance.get(field, [])
        if any(
            ref not in sources or not sources[ref].fresh
            or (field != "title" and sources[ref].kind == "syndicated")
            for ref in refs
        ):
            raise ValueError("invalid public provenance")
        if (
            value is not None and not (field == "status" and value == "unknown")
            and not refs
        ):
            raise ValueError("missing public provenance")
    return expiry


class PublicJobClient:
    """Explicitly opt in to a locally bound fixture/reviewed catalog.

    Only a canonical job fingerprint crosses the boundary. No environment
    proxies, redirects, authentication or stored profile are used. Call
    with refresh=True to check for new revisions before the cache expires.
    """

    def __init__(
        self, *, enabled: bool = False, port: int = 8765,
        cache_seconds: int = 30, clock: Callable[[], datetime] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid local catalog port")
        if type(cache_seconds) is not int or not 0 <= cache_seconds <= 60:
            raise ValueError("invalid cache interval")
        self.enabled = enabled
        self._port = port
        self._ttl = timedelta(seconds=cache_seconds)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._transport = transport
        self._cache: OrderedDict[str, tuple[datetime, PublicJob]] = OrderedDict()

    def clear(self) -> None:
        self._cache.clear()

    async def check(self, fingerprint: str, *, refresh: bool = False) -> CheckResult:
        if not isinstance(fingerprint, str) or not _KEY.fullmatch(fingerprint):
            raise ValueError("expected canonical job fingerprint")
        if not self.enabled:
            self.clear()
            return CheckResult("disabled")
        now = self._clock()
        old = self._cache.get(fingerprint)
        previous = old[1].catalog_revision if old else None
        if old and not refresh and now < old[0]:
            self._cache.move_to_end(fingerprint)
            # Return a copy: callers must not mutate nested cached values.
            job = old[1].model_copy(deep=True)
            return CheckResult("checked" if job.recognized else "unknown", job, previous)
        try:
            async with httpx.AsyncClient(
                transport=self._transport, trust_env=False, follow_redirects=False,
                timeout=3.0,
            ) as client, client.stream(
                "POST", f"http://127.0.0.1:{self._port}/v1/check_job",
                json={"lookup": fingerprint},
            ) as response:
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > _MAX_BODY:
                        raise ValueError("catalog response too large")
            job = PublicJob.model_validate_json(bytes(body))
            now = self._clock()
            expiry = validate_snapshot(job, fingerprint, now)
            if not self.enabled:
                self.clear()
                return CheckResult("disabled")
            deadline = min(now + self._ttl, expiry) if expiry else now + self._ttl
            reset = previous is not None and job.catalog_revision < previous
            if reset:
                self.clear()
            self._cache[fingerprint] = (deadline, job)
            self._cache.move_to_end(fingerprint)
            while len(self._cache) > 128:
                self._cache.popitem(last=False)
            return CheckResult(
                "checked" if job.recognized else "unknown", job.model_copy(deep=True),
                previous, reset,
            )
        except (httpx.HTTPError, ValidationError, ValueError):
            # Do not re-serve a previously open job after a failed refresh.
            self._cache.pop(fingerprint, None)
            return CheckResult("unavailable", previous_revision=previous)
