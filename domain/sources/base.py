"""Shared HTTP, robots, budgeting and refusal machinery for public sources.

All adapters receive their HTTP boundary and clock by injection. Nothing in this
package contacts a network at import or construction time, and no adapter
enumerates boards: every request names a caller-supplied slug or the explicit
RemoteOK feed. A :class:`SourceRegistry` instance is one discovery run: a source
refused with 401/403/429 or by robots is remembered for the rest of that run and
is never retried through another host, path or identity.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
import tomllib
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from importlib import metadata
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from domain.jobs import MAX_SALARY, SalaryPeriod, WorkType
from domain.sources.registry import builtin_adapter_names
from domain.sources.removed import REMOVED_REASON, removal_list

Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]
Monotonic = Callable[[], float]

# Published for employers and boards; an operator overrides it with HIREEX_CONTACT.
DEFAULT_CONTACT = "https://hireex.ai/employers/"
DEFAULT_PAGE_SIZE = 100
DEFAULT_MAX_PAGES = 20
DEFAULT_MIN_INTERVAL = 1.0
DEFAULT_REQUEST_TIMEOUT = 45.0
MAX_SLUG_LENGTH = 128
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_ROBOTS_BYTES = 256_000
MAX_CONTACT_LENGTH = 320
REFUSAL_STATUSES = frozenset({401, 403, 429})
MIN_REST = timedelta(minutes=1)
MAX_REST = timedelta(days=7)
# The shipped set, owned by the registry; adapter_names() reports every
# registered name including plugins. Plugins never extend this tuple.
SOURCE_NAMES: tuple[str, ...] = builtin_adapter_names()

logger = logging.getLogger("hireex.sources.base")

DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0)

_EMAIL_CONTACT = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class SourceFailure(Exception):
    """A source could not complete; the reason is sanitized and user-safe."""

    def __init__(self, source: str, reason: str) -> None:
        self.source = source
        self.reason = reason
        super().__init__(f"{source}: {reason}")


class SourceRefused(SourceFailure):
    """The source refused this run: honor it and do not retry this run.

    ``status`` is set when the source answered with a refusal status; that rests
    the source for later runs too, for as long as ``retry_after`` asks.
    """

    def __init__(
        self, source: str, reason: str, *, status: int | None = None, retry_after: str = ""
    ) -> None:
        super().__init__(source, reason)
        self.status = status
        self.retry_after = retry_after


SalaryFields = tuple[Decimal | None, Decimal | None, str | None, SalaryPeriod | None]
NO_SALARY: SalaryFields = (None, None, None, None)

_WORK_TYPES: dict[str, WorkType] = {
    "onsite": "onsite",
    "on site": "onsite",
    "on-site": "onsite",
    "hybrid": "hybrid",
    "remote": "remote",
}
_PERIODS: dict[str, SalaryPeriod] = {
    "1 year": "year",
    "1 month": "month",
    "1 day": "day",
    "1 hour": "hour",
    "per-year-salary": "year",
    "per-month-salary": "month",
    "per-hour-wage": "hour",
    "year": "year",
    "yearly": "year",
    "annual": "year",
    "annually": "year",
    "month": "month",
    "monthly": "month",
    "hour": "hour",
    "hourly": "hour",
    "day": "day",
    "daily": "day",
}
_CURRENCY = re.compile(r"[A-Z]{3}")


def load_json(source: str, body: bytes) -> object:
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise SourceFailure(source, "returned malformed JSON") from None


def text_field(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def identifier_field(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    return text_field(value)


def web_url(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if any(character.isspace() or ord(character) < 32 for character in value):
        return None
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        return None
    if parts.scheme.casefold() not in {"http", "https"} or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    return value


def map_work_type(value: object) -> WorkType | None:
    text = text_field(value)
    return _WORK_TYPES.get(text.casefold()) if text is not None else None


def map_period(value: object) -> SalaryPeriod | None:
    text = text_field(value)
    return _PERIODS.get(text.casefold()) if text is not None else None


def map_currency(value: object) -> str | None:
    text = text_field(value)
    if text is None:
        return None
    currency = text.upper()
    return currency if _CURRENCY.fullmatch(currency) else None


def amount_value(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount <= 0 or amount > MAX_SALARY:
            return None
        return amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def money_fields(
    min_value: object,
    max_value: object,
    currency: object,
    interval: object,
    *,
    cents: bool = False,
) -> SalaryFields:
    minimum = amount_value(min_value)
    maximum = amount_value(max_value)
    if cents:
        minimum = minimum / 100 if minimum is not None else None
        maximum = maximum / 100 if maximum is not None else None
    if minimum is None and maximum is None:
        return NO_SALARY
    code = map_currency(currency)
    if code is None:
        return NO_SALARY
    if minimum is not None and maximum is not None and minimum > maximum:
        return NO_SALARY
    return minimum, maximum, code, map_period(interval)


def parse_source_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def parse_epoch_ms(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return None




@dataclass(frozen=True, slots=True)
class SourceFailureInfo:
    source: str
    reason: str
    refused: bool


@dataclass(frozen=True, slots=True)
class RawPosting:
    """One untranslated posting as a public source published it.

    For Task 15 normalization: ``work_type`` may be ``None`` when the source does
    not state a mode, ``source_job_id`` may be ``None`` (Ashby can omit it), and
    ``description`` may contain HTML. Optional fields stay ``None`` when the
    source did not state them; nothing is inferred from prose or a logo. A mode the
    board writes in its own location field counts as stated.
    """

    source: str
    source_job_id: str | None
    url: str
    title: str
    company: str
    location: str | None
    work_type: WorkType | None
    salary_min: Decimal | None
    salary_max: Decimal | None
    salary_currency: str | None
    salary_period: SalaryPeriod | None
    keywords: tuple[str, ...]
    description: str
    attribution: str
    posted_at: datetime | None
    collected_at: datetime
    # A mirror may publish the original job URL alongside its own listing.
    original_url: str | None = None
    # A separately attributed upstream source for the wording, if the feed declares one.
    source_lineage: str | None = None
    # When the source says the posting stops being open; None when it does not say.
    closes_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class FetchRequest:
    """An explicit source selection. There is no "fetch everything" mode."""

    source: str
    slug: str | None = None
    feed: str | None = None
    region: str | None = None


class SourceAdapter(Protocol):
    source: str

    def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]: ...


@dataclass(frozen=True, slots=True)
class SourceReport:
    postings: tuple[RawPosting, ...]
    failures: tuple[SourceFailureInfo, ...]
    requests_made: int


def release_version() -> str:
    """The installed release, or the checkout's when nothing is installed."""

    try:
        return metadata.version("hireex")
    except metadata.PackageNotFoundError:
        pass
    try:
        project = Path(__file__).resolve().parents[2] / "pyproject.toml"
        return str(tomllib.loads(project.read_text(encoding="utf-8"))["project"]["version"])
    except (OSError, KeyError, ValueError):
        return "dev"


def source_contact() -> str:
    """The operator's contact, or the project's employer page."""

    return os.environ.get("HIREEX_CONTACT") or DEFAULT_CONTACT


def user_agent_for(contact: object) -> str:
    """Build an honest User-Agent; a blank or unusable contact is rejected."""

    if not isinstance(contact, str):
        raise ValueError("contact must be an email address or http(s) URL")
    if not contact or contact != contact.strip() or len(contact) > MAX_CONTACT_LENGTH:
        raise ValueError("contact must be a non-empty email address or http(s) URL")
    if any(
        character.isspace() or ord(character) < 32 or ord(character) == 127 for character in contact
    ):
        raise ValueError("contact must not contain whitespace or control characters")
    if not _EMAIL_CONTACT.fullmatch(contact):
        parts = urlsplit(contact)
        if parts.scheme.casefold() not in {"http", "https"} or not parts.hostname:
            raise ValueError("contact must be an email address or http(s) URL")
    return f"Hireex/{release_version()} (+{contact})"


def _match_length(pattern: str, path: str) -> int | None:
    anchored = pattern.endswith("$")
    core = pattern[:-1] if anchored else pattern
    expression = "^" + re.escape(core).replace("\\*", ".*")
    if anchored:
        expression += "$"
    return len(pattern) if re.match(expression, path) else None


@dataclass(frozen=True, slots=True)
class RobotsRules:
    """Parsed robots.txt rules with longest-match and allow-on-tie semantics."""

    groups: tuple[tuple[tuple[str, ...], tuple[tuple[bool, str], ...]], ...] = ()

    def allows(self, path: str, agent: str = "hireex") -> bool:
        wanted = agent.split("/")[0].strip().casefold()
        specific = tuple(
            rules for agents, rules in self.groups if wanted in {a.casefold() for a in agents}
        )
        rules = specific or tuple(
            group for agents, group in self.groups if "*" in agents
        )
        best_score = -1
        best_allow = True
        for group in rules:
            for allow, pattern in group:
                if not pattern:
                    continue
                length = _match_length(pattern, path)
                if length is None:
                    continue
                if length > best_score or (length == best_score and allow):
                    best_score = length
                    best_allow = allow
        return best_allow if best_score >= 0 else True


def parse_robots(text: str) -> RobotsRules:
    """Parse the subset of robots.txt that governs public job endpoints."""

    groups: list[tuple[tuple[str, ...], tuple[tuple[bool, str], ...]]] = []
    agents: list[str] = []
    rules: list[tuple[bool, str]] = []

    def flush() -> None:
        if agents:
            groups.append((tuple(agents), tuple(rules)))
        agents.clear()
        rules.clear()

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            flush()
            continue
        if stripped.startswith("#"):
            continue
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        name, separator, value = line.partition(":")
        if not separator:
            continue
        directive = name.strip().casefold()
        target = value.strip()
        if directive == "user-agent":
            if rules:
                flush()
            agents.append(target)
        elif directive in {"allow", "disallow"} and agents:
            rules.append((directive == "allow", target))
    flush()
    return RobotsRules(tuple(groups))


@dataclass
class RequestBudget:
    """A hard request cap for one run; robots and every page are counted."""

    max_requests: int = 50
    used: int = 0

    def __post_init__(self) -> None:
        if isinstance(self.max_requests, bool) or not isinstance(self.max_requests, int):
            raise ValueError("max_requests must be an integer")
        if self.max_requests < 1:
            raise ValueError("max_requests must be positive")
        if isinstance(self.used, bool) or not isinstance(self.used, int) or self.used < 0:
            raise ValueError("used must be a non-negative integer")

    def consume(self, source: str) -> None:
        if self.used >= self.max_requests:
            raise SourceFailure(source, "request budget exhausted")
        self.used += 1


@dataclass
class PoliteLimiter:
    """A per-host minimum interval shared by one run."""

    monotonic: Monotonic
    sleep: Sleep
    min_interval: float
    _last: dict[str, float] = field(default_factory=dict)

    async def wait(self, host: str) -> None:
        last = self._last.get(host)
        now = self.monotonic()
        if last is not None:
            remaining = self.min_interval - (now - last)
            if remaining > 0:
                await self.sleep(remaining)
        self._last[host] = self.monotonic()


@dataclass(frozen=True, slots=True)
class HttpBody:
    status_code: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass
class HttpFetcher:
    client: httpx.AsyncClient
    user_agent: str
    budget: RequestBudget
    limiter: PoliteLimiter
    max_response_bytes: int = MAX_RESPONSE_BYTES
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT

    async def get(
        self,
        url: str,
        source: str,
        *,
        robots: bool = False,
        headers: Mapping[str, str] | None = None,
    ) -> HttpBody:
        require_feed_allowed(source)
        self.budget.consume(source)
        host = urlsplit(url).hostname or ""
        await self.limiter.wait(host)
        limit = MAX_ROBOTS_BYTES if robots else self.max_response_bytes
        try:
            request_headers = dict(headers or {})
            request_headers["User-Agent"] = self.user_agent
            async with asyncio.timeout(self.request_timeout):
                async with self.client.stream("GET", url, headers=request_headers) as response:
                    if response.status_code != 200:
                        return HttpBody(response.status_code, b"", dict(response.headers))
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > limit:
                            raise SourceFailure(source, "response exceeded size limit")
                        chunks.append(chunk)
                    return HttpBody(response.status_code, b"".join(chunks), dict(response.headers))
        except TimeoutError:
            raise SourceFailure(source, "request timed out") from None
        except httpx.HTTPError:
            raise SourceFailure(source, "request failed") from None


@dataclass
class RobotsPolicy:
    fetcher: HttpFetcher
    _cache: dict[str, RobotsRules] = field(default_factory=dict)

    async def allows(self, url: str, source: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        rules = self._cache.get(origin)
        if rules is None:
            robots_url = f"{origin}/robots.txt"
            body = await self.fetcher.get(robots_url, source, robots=True)
            if body.status_code in REFUSAL_STATUSES:
                raise _refusal(source, "robots.txt refused", body)
            if body.status_code in {404, 410}:
                rules = RobotsRules()
            elif body.status_code == 200:
                rules = parse_robots(body.body.decode("utf-8-sig", "replace"))
            elif 300 <= body.status_code < 400:
                raise SourceFailure(source, "robots.txt redirect refused")
            else:
                raise SourceFailure(
                    source, f"robots.txt unavailable with status {body.status_code}"
                )
            self._cache[origin] = rules
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        return rules.allows(path)


class SourceSyncPolicy(Protocol):
    """Durable source-wide admission; a denied claim returns its retry time."""

    async def claim(
        self, source: str, interval_seconds: int, now: datetime
    ) -> datetime | None: ...

    async def defer(self, source: str, until: datetime) -> None: ...

    async def rest(self, source: str, until: datetime) -> None:
        """Remember a refusal so later runs leave the source alone."""
        ...

    async def resting_until(self, source: str) -> datetime | None: ...

    async def jobicy_ids(self, now: datetime) -> list[int]:
        """Return the next eligible batch of stored public Jobicy IDs."""
        ...

    async def record_jobicy_statuses(self, statuses: Mapping[int, str], now: datetime) -> None: ...


@dataclass(frozen=True)
class SourceRuntime:
    fetcher: HttpFetcher
    robots: RobotsPolicy
    clock: Clock
    page_size: int
    max_pages: int
    sync_policy: SourceSyncPolicy | None = None


def rest_period(status: int, retry_after: str, now: datetime) -> timedelta:
    """How long a refusal rests a source: what it asked for, else a default, capped."""

    rest = timedelta(hours=1) if status == 429 else timedelta(hours=24)
    value = retry_after.strip()
    if value and len(value) <= 128:
        try:
            if value.isascii() and value.isdigit():
                rest = timedelta(seconds=int(value))
            else:
                rest = parsedate_to_datetime(value) - now
        except (OverflowError, TypeError, ValueError):
            pass
    return min(max(rest, MIN_REST), MAX_REST)


def _refusal(source: str, reason: str, response: HttpBody) -> SourceRefused:
    return SourceRefused(
        source,
        f"{reason} with status {response.status_code}",
        status=response.status_code,
        retry_after=response.headers.get("retry-after", ""),
    )


def require_ok(source: str, response: HttpBody) -> None:
    if response.status_code in REFUSAL_STATUSES:
        raise _refusal(source, "request refused", response)
    if 300 <= response.status_code < 400:
        raise SourceFailure(source, "redirect refused")
    if response.status_code != 200:
        raise SourceFailure(source, f"request failed with status {response.status_code}")


def require_feed_allowed(source: str) -> None:
    """Stop direct adapter calls before a feed claim, robots check or HTTP request."""

    if removal_list().feed(source):
        raise SourceFailure(source, "feed removed by board policy")


def require_slug(request: FetchRequest, source: str, pattern: re.Pattern[str], label: str) -> str:
    if request.feed is not None:
        raise ValueError(f"{source} does not accept a feed")
    if (
        not isinstance(request.slug, str)
        or len(request.slug) > MAX_SLUG_LENGTH
        or not pattern.fullmatch(request.slug)
    ):
        raise ValueError(f"{source} {label} is invalid")
    return request.slug


_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_ASHBY_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}(?:\.[A-Za-z0-9][A-Za-z0-9_-]{0,63})*")
_GREENHOUSE_SLUG = _SLUG
_LEVER_SLUG = _SLUG


class SourceRegistry:
    """One run's adapters. Refusals are terminal for this instance only.

    Postings yielded before a later failure are real source results and are kept;
    the failure is reported alongside them so the caller can distinguish partial
    from complete source runs.
    """

    def __init__(
        self,
        adapters: Mapping[str, SourceAdapter],
        budget: RequestBudget,
        client: httpx.AsyncClient,
        unavailable: Mapping[str, str] | None = None,
        sync_policy: SourceSyncPolicy | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._sync_policy = sync_policy
        self._clock = clock or (lambda: datetime.now(UTC))
        self._adapters = dict(adapters)
        self.budget = budget
        self._client = client
        self._unavailable = dict(unavailable or {})
        self._refused: dict[str, str] = {}

    @property
    def sources(self) -> tuple[str, ...]:
        return tuple(self._adapters)

    async def stream(self, request: FetchRequest) -> AsyncGenerator[RawPosting, None]:
        source = request.source
        removed = removal_list()
        if isinstance(source, str) and removed.feed(source):
            raise SourceFailure(source, "feed removed by board policy")
        if isinstance(source, str) and request.slug and removed.board(source, request.slug):
            raise SourceFailure(source, REMOVED_REASON)
        adapter = self._adapters.get(source) if isinstance(source, str) else None
        if adapter is None:
            if isinstance(source, str) and source in self._unavailable:
                raise SourceFailure(source, self._unavailable[source])
            raise ValueError("unknown source")
        if source in self._refused:
            raise SourceRefused(source, self._refused[source])
        if self._sync_policy is not None:
            until = await self._sync_policy.resting_until(source)
            if until is not None and until > self._clock():
                raise SourceRefused(source, f"resting until {until.isoformat()} after a refusal")
        try:
            async for posting in adapter.fetch(request):
                if not removed.posting(
                    posting.source, posting.company, posting.url, posting.original_url
                ):
                    yield posting
        except SourceRefused as error:
            self._refused[source] = error.reason
            if self._sync_policy is not None and error.status is not None:
                now = self._clock()
                until = now + rest_period(error.status, error.retry_after, now)
                try:
                    await self._sync_policy.rest(source, until)
                except Exception:
                    # The refusal itself still ends this run for the source.
                    logger.warning("could not persist the rest period of %s", source)
            raise

    async def collect(self, requests: Sequence[FetchRequest]) -> SourceReport:
        started = self.budget.used
        postings: list[RawPosting] = []
        failures: list[SourceFailureInfo] = []
        for request in requests:
            try:
                async for posting in self.stream(request):
                    postings.append(posting)
            except SourceRefused as error:
                failures.append(SourceFailureInfo(error.source, error.reason, True))
            except SourceFailure as error:
                failures.append(SourceFailureInfo(error.source, error.reason, False))
        return SourceReport(
            postings=tuple(postings),
            failures=tuple(failures),
            requests_made=self.budget.used - started,
        )

    async def __aenter__(self) -> SourceRegistry:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: object,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()


def build_registry(
    contact: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    budget: RequestBudget | None = None,
    clock: Clock | None = None,
    monotonic: Monotonic = time.monotonic,
    sleep: Sleep = asyncio.sleep,
    min_interval: float = DEFAULT_MIN_INTERVAL,
    max_response_bytes: int = MAX_RESPONSE_BYTES,
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_pages: int = DEFAULT_MAX_PAGES,
    sync_policy: SourceSyncPolicy | None = None,
) -> SourceRegistry:
    """Create adapters and an HTTP client without performing any request."""

    user_agent = user_agent_for(contact)
    if not isinstance(max_response_bytes, int) or isinstance(max_response_bytes, bool):
        raise ValueError("max_response_bytes must be an integer")
    if max_response_bytes < 1:
        raise ValueError("max_response_bytes must be positive")
    if not isinstance(request_timeout, (int, float)) or isinstance(request_timeout, bool):
        raise ValueError("request_timeout must be a number")
    if not math.isfinite(request_timeout) or request_timeout <= 0:
        raise ValueError("request_timeout must be a positive finite number")
    if not isinstance(page_size, int) or isinstance(page_size, bool) or page_size < 1:
        raise ValueError("page_size must be a positive integer")
    if not isinstance(max_pages, int) or isinstance(max_pages, bool) or max_pages < 1:
        raise ValueError("max_pages must be a positive integer")
    if not isinstance(min_interval, (int, float)) or isinstance(min_interval, bool):
        raise ValueError("min_interval must be a number")
    if not math.isfinite(min_interval) or min_interval <= 0:
        raise ValueError("min_interval must be a positive finite number")

    run_budget = budget if budget is not None else RequestBudget()
    client = httpx.AsyncClient(
        transport=transport,
        timeout=DEFAULT_TIMEOUT,
        trust_env=False,
        follow_redirects=False,
        headers={"User-Agent": user_agent},
    )
    fetcher = HttpFetcher(
        client=client,
        user_agent=user_agent,
        budget=run_budget,
        limiter=PoliteLimiter(monotonic=monotonic, sleep=sleep, min_interval=float(min_interval)),
        max_response_bytes=max_response_bytes,
        request_timeout=request_timeout,
    )
    runtime = SourceRuntime(
        fetcher=fetcher,
        robots=RobotsPolicy(fetcher=fetcher),
        clock=clock if clock is not None else (lambda: datetime.now(UTC)),
        page_size=page_size,
        max_pages=max_pages,
        sync_policy=sync_policy,
    )

    from domain.sources.registry import list_adapters

    adapters: dict[str, SourceAdapter] = {}
    unavailable: dict[str, str] = {}
    for entry in list_adapters():
        if entry.factory is None:
            unavailable[entry.name] = entry.unavailable_reason or "source unavailable"
            continue
        try:
            adapters[entry.name] = entry.factory(runtime)
        except Exception:  # noqa: BLE001 - one broken plugin must not disable the rest
            unavailable[entry.name] = "source adapter could not be initialized"
            logger.warning("job-source adapter %s could not be built", entry.name, exc_info=True)
    return SourceRegistry(
        adapters,
        run_budget,
        client,
        unavailable=unavailable,
        sync_policy=sync_policy,
        clock=clock,
    )


__all__ = [
    "DEFAULT_MAX_PAGES",
    "DEFAULT_MIN_INTERVAL",
    "DEFAULT_PAGE_SIZE",
    "MAX_RESPONSE_BYTES",
    "REFUSAL_STATUSES",
    "SOURCE_NAMES",
    "FetchRequest",
    "HttpBody",
    "HttpFetcher",
    "PoliteLimiter",
    "RawPosting",
    "RequestBudget",
    "RobotsPolicy",
    "RobotsRules",
    "SourceAdapter",
    "SourceFailure",
    "SourceFailureInfo",
    "SourceRefused",
    "SourceRegistry",
    "SourceReport",
    "SourceRuntime",
    "SourceSyncPolicy",
    "build_registry",
    "parse_robots",
    "require_ok",
    "require_slug",
    "user_agent_for",
]
