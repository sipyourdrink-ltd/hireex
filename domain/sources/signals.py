"""Opt-in signal adapters and deterministic company resolution.

A signal is an observation that may indicate hiring, not a posting. Adapters
here only ever contact the canonical Hacker News search host or a funding RSS
feed the caller named explicitly; constructing a registry performs no request.
The Hacker News adapter reads the public HN Algolia search index
(``hn.algolia.com``, no API key) for stories matching the caller's query,
plus the monthly ``Ask HN: Who is hiring?`` thread and the HN ``job`` items
the index tags as job posts. It never contacts another host, never follows
redirects, and honors robots.txt through the shared policy. Mentions are
extracted verbatim from the fetched text against the caller's own watched
companies; a company is only ever resolved to a persisted watched company,
never guessed from a board URL or title text.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Protocol
from urllib.parse import urlencode
from xml.etree import ElementTree

from domain.sources.base import (
    HttpFetcher,
    PoliteLimiter,
    RequestBudget,
    RobotsPolicy,
    SourceFailure,
    SourceRuntime,
    parse_source_datetime,
    text_field,
    web_url,
)

SIGNAL_CHANNELS: tuple[str, ...] = ("hn", "funding_rss")
HN_ENDPOINT = "https://hn.algolia.com/api/v1/search_by_date"
HN_ITEM = "https://news.ycombinator.com/item?id="
# Bounded extra coverage for the HN channel only: the monthly
# "Ask HN: Who is hiring?" thread and the index's own _tags=job items.
HN_THREAD_AUTHOR = "whoishiring"
HN_THREAD_QUERY = "Who is hiring"
HN_JOB_TAG = "job"
HN_SOURCE = "hn"
MAX_QUERY_LENGTH = 200
MAX_TEXT_LENGTH = 4000
MAX_MENTIONS = 20
MAX_WATCHED = 200
MAX_SIGNALS_PER_PAGE = 50
MAX_STRING = 500
DEFAULT_STRENGTH = 0.5

_WHITESPACE = re.compile(r"\s+")
_SKIP_TAGS = frozenset({"script", "style"})


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag in {"p", "div", "li", "br", "tr"}:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)


def plain_text(value: str) -> str:
    if "<" not in value:
        return _WHITESPACE.sub(" ", value).strip()
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
    return _WHITESPACE.sub(" ", "".join(parser._parts)).strip()


def normalize_company(value: str) -> str:
    text = unicodedata.normalize("NFKC", value)
    return _WHITESPACE.sub(" ", text).casefold().strip()


@dataclass(frozen=True, slots=True)
class RawSignal:
    """One observation as a source published it; nothing is inferred."""

    channel: str
    source_url: str
    source_text: str
    mentions: tuple[str, ...]
    strength: float
    observed_at: datetime
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.channel not in SIGNAL_CHANNELS:
            raise ValueError("unrecognized signal channel")
        if web_url(self.source_url) is None:
            raise ValueError("signal source_url must be an http(s) URL")
        if not isinstance(self.source_text, str) or not self.source_text.strip():
            raise ValueError("signal source_text must be non-empty")
        if len(self.source_text) > MAX_TEXT_LENGTH:
            raise ValueError(f"signal source_text must be at most {MAX_TEXT_LENGTH} characters")
        if not isinstance(self.mentions, tuple) or len(self.mentions) > MAX_MENTIONS:
            raise ValueError("signal mentions must be a bounded tuple")
        if any(not isinstance(item, str) or not item.strip() for item in self.mentions):
            raise ValueError("signal mentions must be non-empty strings")
        if (
            isinstance(self.strength, bool)
            or not isinstance(self.strength, (int, float))
            or not 0.0 <= float(self.strength) <= 1.0
        ):
            raise ValueError("signal strength must be between 0 and 1")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("signal observed_at must include a timezone")


@dataclass(frozen=True, slots=True)
class Resolution:
    kind: str
    company: str | None = None
    candidates: tuple[str, ...] = ()

    @property
    def resolved(self) -> bool:
        return self.kind == "resolved"


@dataclass(frozen=True, slots=True)
class ClassificationOutcome:
    """A model's answer about an observation, bounded and untrusted."""

    kind: str
    company: str | None = None
    model: str | None = None
    reason: str | None = None


class SignalClassifier(Protocol):
    async def classify(
        self, signal: RawSignal, candidates: Sequence[str]
    ) -> Mapping[str, Any] | ClassificationOutcome: ...


@dataclass(frozen=True, slots=True)
class SignalResolution:
    resolution: str
    company: str | None
    classification: str
    model: str | None = None


def _mention_pattern(name: str) -> re.Pattern[str]:
    return re.compile(
        r"(?<![\w])" + re.escape(normalize_company(name)) + r"(?![\w])", re.IGNORECASE
    )


def find_mentions(text: str, watched: Sequence[str]) -> tuple[str, ...]:
    """Return the watched names named verbatim in ``text``, in caller order."""

    if not isinstance(text, str):
        return ()
    normalized = normalize_company(text)
    return tuple(
        name
        for name in dict.fromkeys(watched)
        if name.strip() and _mention_pattern(name).search(normalized)
    )


def resolve_company(mentions: Sequence[str], watched: Sequence[str]) -> Resolution:
    """Deterministic resolution: none, one, or several watched companies."""

    watched_by_key = {normalize_company(name): name for name in watched if name.strip()}
    matched: list[str] = []
    for mention in mentions:
        canonical = watched_by_key.get(normalize_company(mention))
        if canonical is not None and canonical not in matched:
            matched.append(canonical)
    if not matched:
        return Resolution("unresolved")
    if len(matched) > 1:
        return Resolution("ambiguous", None, tuple(matched))
    return Resolution("resolved", matched[0], tuple(matched))


def _coerce_outcome(
    value: Mapping[str, Any] | ClassificationOutcome,
) -> ClassificationOutcome:
    if isinstance(value, ClassificationOutcome):
        return value
    if not isinstance(value, Mapping):
        return ClassificationOutcome("error", reason="malformed classifier answer")
    kind = value.get("kind")
    if kind not in {"resolved", "none", "error"}:
        return ClassificationOutcome("error", reason="malformed classifier answer")
    company = value.get("company")
    model = value.get("model")
    return ClassificationOutcome(
        kind,
        company if isinstance(company, str) else None,
        model if isinstance(model, str) else None,
        value.get("reason") if isinstance(value.get("reason"), str) else None,
    )


def _model_call(payload: Mapping[str, Any]) -> str:
    model = payload.get("model")
    return model[:120] if isinstance(model, str) and model else "unknown"


async def classify_signal(
    signal: RawSignal,
    watched: Sequence[str],
    *,
    classifier: SignalClassifier | None = None,
) -> SignalResolution:
    """Deterministic resolution first; a model may only fill an unresolved gap."""

    deterministic = resolve_company(signal.mentions, watched)
    if deterministic.kind == "resolved":
        return SignalResolution("resolved", deterministic.company, "deterministic")
    if deterministic.kind == "ambiguous":
        return SignalResolution("ambiguous", None, "not_configured")
    if classifier is None:
        return SignalResolution("unresolved", None, "not_configured")

    try:
        payload = await classifier.classify(signal, tuple(watched))
        outcome = _coerce_outcome(payload)
    except Exception:
        return SignalResolution("unresolved", None, "error")
    if outcome.kind == "error":
        return SignalResolution("unresolved", None, "error", outcome.model)
    if outcome.kind != "resolved" or outcome.company is None:
        return SignalResolution("unresolved", None, "model", outcome.model)

    canonical = {normalize_company(name): name for name in watched if name.strip()}
    matched = canonical.get(normalize_company(outcome.company))
    if matched is None:
        return SignalResolution("unresolved", None, "model", outcome.model)
    return SignalResolution("resolved", matched, "model", outcome.model)


@dataclass(frozen=True, slots=True)
class SignalFetchRequest:
    channel: str
    query: str | None = None
    feed: str | None = None

    def __post_init__(self) -> None:
        if self.channel not in SIGNAL_CHANNELS:
            raise ValueError("unrecognized signal channel")
        if self.query is not None and (
            not isinstance(self.query, str)
            or not self.query.strip()
            or len(self.query) > MAX_QUERY_LENGTH
        ):
            raise ValueError("signal query must be non-empty and bounded")
        if self.feed is not None and web_url(self.feed) is None:
            raise ValueError("signal feed must be an http(s) URL")


@dataclass(frozen=True, slots=True)
class SignalFailureInfo:
    channel: str
    reason: str


@dataclass(frozen=True, slots=True)
class SignalReport:
    signals: tuple[RawSignal, ...]
    failures: tuple[SignalFailureInfo, ...]
    requests_made: int


def _safe_reason(reason: object) -> str:
    text = _WHITESPACE.sub(" ", str(reason))
    text = "".join(character for character in text if character.isprintable())
    return text[:MAX_STRING] or "signal source failed"


class HackerNewsSignalAdapter:
    channel = "hn"

    def __init__(self, runtime: SourceRuntime, watched: Sequence[str]) -> None:
        self.runtime = runtime
        self.watched = tuple(watched)[:MAX_WATCHED]

    async def fetch(self, request: SignalFetchRequest) -> AsyncIterator[RawSignal]:
        if request.channel != self.channel:
            raise ValueError("hacker news adapter received another channel")
        if request.feed is not None:
            raise ValueError("hn does not accept a feed")
        query = request.query if request.query is not None else "hiring"
        page_size = self.runtime.page_size
        queries: tuple[tuple[str, str], ...] = (
            (query, "story"),
            (HN_THREAD_QUERY, f"story,author_{HN_THREAD_AUTHOR}"),
            (query, HN_JOB_TAG),
        )
        seen: set[str] = set()
        for text, tags in queries:
            if len(seen) >= page_size:
                break
            url = f"{HN_ENDPOINT}?" + urlencode(
                {"query": text, "tags": tags, "hitsPerPage": page_size}
            )
            if not await self.runtime.robots.allows(url, self.channel):
                raise SourceFailure(self.channel, "robots.txt disallows the requested path")
            response = await self.runtime.fetcher.get(url, self.channel)
            self._require_ok(response)
            try:
                payload = json.loads(response.body)
            except (ValueError, UnicodeDecodeError):
                raise SourceFailure(self.channel, "returned malformed JSON") from None
            if not isinstance(payload, Mapping) or not isinstance(payload.get("hits"), list):
                raise SourceFailure(self.channel, "returned an unexpected payload")
            for hit in payload["hits"][:page_size]:
                signal = self._signal(hit)
                if signal is None:
                    continue
                object_id = signal.metadata.get("object_id")
                if isinstance(object_id, str):
                    if object_id in seen:
                        continue
                    seen.add(object_id)
                yield signal

    def _require_ok(self, response: Any) -> None:
        if response.status_code in {401, 403, 429}:
            raise SourceFailure(self.channel, f"request refused with status {response.status_code}")
        if response.status_code != 200:
            raise SourceFailure(self.channel, f"request failed with status {response.status_code}")

    def _signal(self, hit: object) -> RawSignal | None:
        if not isinstance(hit, Mapping):
            return None
        object_id = hit.get("objectID")
        title = text_field(hit.get("title"))
        if not isinstance(object_id, str) or title is None:
            return None
        raw_url = web_url(hit.get("url"))
        story_url = raw_url or f"{HN_ITEM}{object_id}"
        extra = plain_text(text_field(hit.get("story_text")) or "")
        text_value = f"{title} {extra}".strip()[:MAX_TEXT_LENGTH]
        observed_at = parse_source_datetime(hit.get("created_at")) or self.runtime.clock()
        strength = DEFAULT_STRENGTH
        raw_tags = hit.get("_tags")
        tags = tuple(
            tag for tag in raw_tags if isinstance(tag, str)
        ) if isinstance(raw_tags, list) else ()
        raw_text = text_field(hit.get("story_text"))
        return RawSignal(
            channel=self.channel,
            source_url=story_url,
            source_text=text_value,
            mentions=find_mentions(text_value, self.watched),
            strength=strength,
            observed_at=observed_at,
            metadata={
                "object_id": object_id,
                "points": hit.get("points"),
                "title": title,
                "author": text_field(hit.get("author")),
                "url": raw_url,
                "created_at": text_field(hit.get("created_at")),
                "num_comments": hit.get("num_comments"),
                "story_text": raw_text,
                "tags": tags,
            },
        )


class FundingRssSignalAdapter:
    channel = "funding_rss"

    def __init__(self, runtime: SourceRuntime, watched: Sequence[str]) -> None:
        self.runtime = runtime
        self.watched = tuple(watched)[:MAX_WATCHED]

    async def fetch(self, request: SignalFetchRequest) -> AsyncIterator[RawSignal]:
        if request.channel != self.channel:
            raise ValueError("funding rss adapter received another channel")
        if request.feed is None:
            raise ValueError("funding_rss requires an explicit feed URL")
        if not await self.runtime.robots.allows(request.feed, self.channel):
            raise SourceFailure(self.channel, "robots.txt disallows the requested path")
        response = await self.runtime.fetcher.get(request.feed, self.channel)
        if response.status_code in {401, 403, 429}:
            raise SourceFailure(self.channel, f"request refused with status {response.status_code}")
        if response.status_code != 200:
            raise SourceFailure(self.channel, f"request failed with status {response.status_code}")
        try:
            root = ElementTree.fromstring(response.body)
        except ElementTree.ParseError:
            raise SourceFailure(self.channel, "returned malformed XML") from None
        for item in root.iter():
            if item.tag.rsplit("}", 1)[-1] != "item":
                continue
            signal = self._signal(item)
            if signal is not None:
                yield signal

    def _child(self, item: ElementTree.Element, *names: str) -> str | None:
        for child in item:
            if child.tag.rsplit("}", 1)[-1] in names:
                return text_field(child.text)
        return None

    def _signal(self, item: ElementTree.Element) -> RawSignal | None:
        title = self._child(item, "title")
        link = web_url(self._child(item, "link"))
        if title is None or link is None:
            return None
        summary = plain_text(self._child(item, "description", "summary") or "")
        text_value = f"{title} {summary}".strip()[:MAX_TEXT_LENGTH]
        published = self._child(item, "pubDate", "published", "updated")
        observed_at = self.runtime.clock()
        if published is not None:
            try:
                parsed = parsedate_to_datetime(published)
            except (TypeError, ValueError):
                parsed = None
            if parsed is not None:
                observed_at = (
                    parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
                )
        return RawSignal(
            channel=self.channel,
            source_url=link,
            source_text=text_value,
            mentions=find_mentions(text_value, self.watched),
            strength=DEFAULT_STRENGTH,
            observed_at=observed_at,
            metadata={},
        )


class SignalRegistry:
    """One collection's adapters and request budget; construction is offline."""

    def __init__(
        self,
        adapters: Mapping[str, Any],
        budget: RequestBudget,
        client: Any,
    ) -> None:
        self.adapters = dict(adapters)
        self.budget = budget
        self._client = client

    async def collect(self, requests: Sequence[SignalFetchRequest]) -> SignalReport:
        started = self.budget.used
        signals: list[RawSignal] = []
        failures: list[SignalFailureInfo] = []
        for request in requests:
            adapter = self.adapters.get(request.channel)
            if adapter is None:
                failures.append(SignalFailureInfo(request.channel, "unknown signal channel"))
                continue
            try:
                async for signal in adapter.fetch(request):
                    signals.append(signal)
            except SourceFailure as error:
                failures.append(SignalFailureInfo(error.source, error.reason))
        return SignalReport(
            signals=tuple(signals),
            failures=tuple(failures),
            requests_made=self.budget.used - started,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> SignalRegistry:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()


def signal_input_hash(kind: str, payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        {"kind": kind, "payload": payload}, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_signal_registry(
    contact: str,
    watched: Sequence[str],
    *,
    transport: Any | None = None,
    budget: RequestBudget | None = None,
    clock: Any | None = None,
    monotonic: Any | None = None,
    sleep: Any | None = None,
    page_size: int = 20,
) -> SignalRegistry:
    """Create signal adapters and an HTTP client without performing a request."""

    import asyncio
    import time

    import httpx

    if not isinstance(watched, Sequence) or isinstance(watched, (str, bytes)):
        raise ValueError("watched must be a sequence of company names")
    names = tuple(name for name in watched if isinstance(name, str) and name.strip())
    if len(names) > MAX_WATCHED:
        raise ValueError(f"at most {MAX_WATCHED} watched companies are supported")
    if not isinstance(page_size, int) or isinstance(page_size, bool) or page_size < 1:
        raise ValueError("page_size must be a positive integer")
    page_size = min(page_size, MAX_SIGNALS_PER_PAGE)

    from domain.sources.base import DEFAULT_REQUEST_TIMEOUT, user_agent_for

    user_agent = user_agent_for(contact)
    run_budget = budget if budget is not None else RequestBudget()
    client = httpx.AsyncClient(
        transport=transport,
        timeout=DEFAULT_REQUEST_TIMEOUT,
        trust_env=False,
        follow_redirects=False,
        headers={"User-Agent": user_agent},
    )
    fetcher = HttpFetcher(
        client=client,
        user_agent=user_agent,
        budget=run_budget,
        limiter=PoliteLimiter(
            monotonic=monotonic or time.monotonic,
            sleep=sleep or asyncio.sleep,
            min_interval=1.0,
        ),
    )
    runtime = SourceRuntime(
        fetcher=fetcher,
        robots=RobotsPolicy(fetcher=fetcher),
        clock=clock or (lambda: datetime.now(UTC)),
        page_size=page_size,
        max_pages=1,
    )
    adapters = {
        "hn": HackerNewsSignalAdapter(runtime, names),
        "funding_rss": FundingRssSignalAdapter(runtime, names),
    }
    return SignalRegistry(adapters, run_budget, client)


__all__ = [
    "DEFAULT_STRENGTH",
    "HN_ENDPOINT",
    "HN_JOB_TAG",
    "HN_SOURCE",
    "HN_THREAD_AUTHOR",
    "HN_THREAD_QUERY",
    "MAX_SIGNALS_PER_PAGE",
    "SIGNAL_CHANNELS",
    "ClassificationOutcome",
    "FundingRssSignalAdapter",
    "HackerNewsSignalAdapter",
    "RawSignal",
    "Resolution",
    "SignalClassifier",
    "SignalFailureInfo",
    "SignalFetchRequest",
    "SignalRegistry",
    "SignalReport",
    "SignalResolution",
    "build_signal_registry",
    "classify_signal",
    "find_mentions",
    "normalize_company",
    "plain_text",
    "resolve_company",
    "signal_input_hash",
]
