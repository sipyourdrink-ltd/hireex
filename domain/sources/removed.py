"""Employer and board exclusions, including the two feeds without slugs.

``removed.json`` ships with every release. An operator can add entries without
editing code through ``HIREEX_REMOVED_BOARDS``, a comma or space separated list
of ``source:slug`` pairs. A malformed entry raises: silently ignoring one would
keep showing an employer who asked to be removed.

Only jobicy:* and remoteok:* select a whole feed. A feed matches by source
or by a link to the feed, never by company name. For employer entries,
aggregator and CSV rows still match an employer from any source.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

ENV_VAR = "HIREEX_REMOVED_BOARDS"
REMOVED_REASON = "removed at the employer's request"
SHIPPED_LIST = Path(__file__).with_name("removed.json")
COMPANY_ONLY_SOURCES = ("airtable", "jobicy", "remoteok")

_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_SLUG = re.compile(r"[a-z0-9][a-z0-9_.-]{0,99}")
_END = r"(?:[/?#]|$)"
# Written in the regular expression subset that Python and PostgreSQL share.
_FEED_URLS = {
    "jobicy": r"^https?://jobicy\.com(?::[0-9]+)?/(?:jobs/[^/?#]+|api/jobs)" + _END,
    "remoteok": (
        r"^https?://remoteok\.com(?::[0-9]+)?/(?:remote-jobs/[^/?#]+|jobs/[^/?#]+"
        r"|api|remote-jobs\.json)" + _END
    ),
}
_BOARD_URLS: Mapping[str, tuple[str, ...]] = {
    "greenhouse": (
        r"//(?:boards|boards\.eu|job-boards|job-boards\.eu)\.greenhouse\.io/{slug}" + _END,
        r"//boards-api\.greenhouse\.io/v1/boards/{slug}" + _END,
        r"greenhouse\.io/embed/[^?#]*\?(?:[^#]*&)?for={slug}(?:[&#]|$)",
    ),
    "lever": (
        r"//(?:jobs|jobs\.eu)\.lever\.co/{slug}" + _END,
        r"//api(?:\.eu)?\.lever\.co/v0/postings/{slug}" + _END,
    ),
    "ashby": (
        r"//jobs\.ashbyhq\.com/{slug}" + _END,
        r"//api\.ashbyhq\.com/posting-api/job-board/{slug}" + _END,
    ),
    "smartrecruiters": (
        r"//(?:careers|jobs)\.smartrecruiters\.com/{slug}" + _END,
        r"//api\.smartrecruiters\.com/v1/companies/{slug}" + _END,
    ),
    "workable": (r"//apply\.workable\.com/{slug}" + _END, r"//{slug}\.workable\.com" + _END),
    "rippling": (r"//ats\.rippling\.com/(?:[a-z][a-z]-[a-z][a-z]/)?{slug}/jobs" + _END,),
}


def company_key(value: str) -> str:
    """Letters and digits only, so "Acme Inc." and ``acme-inc`` compare equal."""

    return re.sub(r"[\W_]+", "", value.casefold())


def feed_key(url: str | None) -> str | None:
    """Keep only the feed name for a mirror, independent of today's exclusions."""

    if url is None:
        return None
    for source, pattern in _FEED_URLS.items():
        if re.search(pattern, url, re.IGNORECASE):
            return f"{source}:*"
    return None


@dataclass(frozen=True, slots=True)
class RemovalList:
    entries: frozenset[tuple[str, str]] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.entries)

    def feed(self, source: str) -> bool:
        return (source, "*") in self.entries

    def company_keys(self) -> dict[str, list[str]]:
        """Company keys to refuse, per posting source."""

        keys: dict[str, set[str]] = {}
        for source, slug in self.entries:
            if slug == "*":
                continue
            for target in (source, *COMPANY_ONLY_SOURCES):
                keys.setdefault(target, set()).add(company_key(slug))
        return {source: sorted(values) for source, values in sorted(keys.items())}

    def url_pattern(self) -> str | None:
        """One case-insensitive pattern for every removed board link."""

        patterns = [
            template.replace("{slug}", re.escape(slug))
            for source, slug in sorted(self.entries)
            for template in _BOARD_URLS.get(source, ())
        ]
        patterns.extend(_FEED_URLS[source] for source in sorted(_FEED_URLS) if self.feed(source))
        return "|".join(patterns) or None

    def board(self, source: str, slug: str) -> bool:
        return (source, slug.strip().casefold()) in self.entries

    def posting(self, source: str, company: str, *urls: str | None) -> bool:
        if not self.entries:
            return False
        if self.feed(source):
            return True
        if company_key(company) in self.company_keys().get(source, ()):
            return True
        pattern = self.url_pattern()
        return pattern is not None and any(
            url is not None and re.search(pattern, url, re.IGNORECASE) for url in urls
        )


def _entry(source: object, slug: object, origin: str) -> tuple[str, str]:
    if isinstance(source, str) and source in _FEED_URLS and slug == "*":
        return source, slug
    if (
        not isinstance(source, str)
        or not isinstance(slug, str)
        or not _SOURCE.fullmatch(source)
        or not _SLUG.fullmatch(slug)
        or not company_key(slug)
    ):
        raise ValueError(f"malformed removal entry in {origin}")
    return source, slug


@lru_cache(maxsize=4)
def _shipped(path: Path) -> frozenset[tuple[str, str]]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError(f"{path.name} must be a JSON array")
    entries = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"source", "slug", "since"}:
            raise ValueError(f"malformed removal entry in {path.name}")
        date.fromisoformat(row["since"])
        entries.add(_entry(row["source"], row["slug"], path.name))
    return frozenset(entries)


def removal_list(environ: Mapping[str, str] | None = None) -> RemovalList:
    """The shipped entries plus the operator's own."""

    env = os.environ if environ is None else environ
    entries = set(_shipped(SHIPPED_LIST))
    for item in re.split(r"[,\s]+", env.get(ENV_VAR, "").strip().casefold()):
        if item:
            source, _, slug = item.partition(":")
            entries.add(_entry(source, slug, ENV_VAR))
    return RemovalList(frozenset(entries))
