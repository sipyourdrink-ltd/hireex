"""Canonical company-name derivation from domains and signals.

The Discovery agent's Step-1 exact-domain lane previously set
``agent_companies.name_canonical`` to ``domain.split(".", 1)[0].capitalize()``
which blindly titled the left-most label. On sub-domained hostnames like
``www.temporal.io`` / ``careers.tether.io`` / ``ats.rippling.com`` that
yielded pure noise ("Www", "Careers", "Ats") — 278 real leads landed in
``/agent/companies`` with garbage display names after commit a55473a.

This module is the single source of truth for mapping a raw domain or
signal onto a human-readable canonical name:

* :func:`canonical_name_from_domain` strips noise sub-domains
  (``www``, ``careers``, ``jobs``, ``ats``, ``join`` …), recognises
  known ATS hosts (``*.greenhouse.io``, ``*.workable.com``, …) and
  pulls the tenant slug from the sub-domain while stripping numeric
  suffixes (``testgorilla-1680540968.teamtailor.com`` → ``TestGorilla``).
* :func:`canonical_name_from_signal` prefers adapter-supplied metadata
  (``signal.metadata['company_name'] | 'organization'`` or the first
  ``entity_mentions[*]`` of kind ``company``) and falls back to the
  domain extractor.
* :func:`is_person_domain_like` detects ``first.last`` handles so we
  never mint a company row for a personal name harvested out of a
  ``conf_speaker`` / ``github_contributor`` signal.
* :func:`is_rejected_domain` rejects ``*.github.io`` personal pages
  and other host patterns that should never become company rows.

All helpers are pure functions — no I/O, no DB — so callers in the
resolver, the fire-query dispatcher, and bulk-rename scripts can share
exactly the same algorithm.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from core.agents.models import AgentSignal

# --------------------------------------------------------------------------- #
# Constant tables.
# --------------------------------------------------------------------------- #


# Sub-domain labels that are pure operational noise — the real company
# name lives one label further right. Lower-cased; callers lowercase
# before comparing.
_NOISE_SUBDOMAINS: frozenset[str] = frozenset(
    {
        "www",
        "app",
        "apps",
        "careers",
        "career",
        "jobs",
        "job",
        "hire",
        "hiring",
        "work",
        "ats",
        "hi",
        "join",
        "about",
        "boards",
        "apply",
        "talent",
        "recruiting",
        "recruit",
    },
)


# Known ATS hosts. When a domain's *suffix* matches one of these, the
# tenant's slug lives in the left-most label of the sub-domain
# (``acme-inc.greenhouse.io`` → slug ``acme-inc``). The slug then
# undergoes the same Title-Case / hyphen-split treatment as a bare
# second-level label.
_ATS_HOSTS: frozenset[str] = frozenset(
    {
        "greenhouse.io",
        "lever.co",
        "workable.com",
        "teamtailor.com",
        "ashbyhq.com",
        "smartrecruiters.com",
        "jobvite.com",
        "recruitee.com",
        "bamboohr.com",
        "icims.com",
        "myworkdayjobs.com",
        "rippling-ats.com",
    },
)


# Hosts whose sub-domain hands us a personal page, not a company page.
# We reject outright; the allowlist is reserved for future org pages.
_REJECTED_SUFFIXES: frozenset[str] = frozenset({"github.io"})


# Title-Case exceptions for well-known brand capitalisations that the
# default ``.title()`` would butcher. Keys are the lower-cased slug.
_BRAND_TITLECASE: dict[str, str] = {
    "testgorilla": "TestGorilla",
    "crazygames": "CrazyGames",
    "github": "GitHub",
    "gitlab": "GitLab",
    "linkedin": "LinkedIn",
    "youtube": "YouTube",
    "openai": "OpenAI",
    "deepmind": "DeepMind",
    "mongodb": "MongoDB",
    "postgresql": "PostgreSQL",
    "javascript": "JavaScript",
    "typescript": "TypeScript",
    "gitbook": "GitBook",
    "paypal": "PayPal",
    "ebay": "eBay",
    "ironcap": "IronCap",
}


# Trailing numeric suffix applied by some ATS tenants, e.g. Teamtailor's
# ``testgorilla-1680540968.teamtailor.com``. The numeric tail carries
# zero signal; we drop it before Title-Casing.
_NUMERIC_SUFFIX_RE = re.compile(r"-\d+$")


# Valid domain shape — at least one dot and a two-plus-char TLD. Used
# to tell ``hani.benhabiles`` (a personal handle) apart from
# ``temporal.io`` (a real domain).
_VALID_DOMAIN_RE = re.compile(
    r"^[a-z0-9][a-z0-9.-]*\.[a-z]{2,24}$",
    re.IGNORECASE,
)


# "First Last" in raw_text — Title-case pair of alphabetic words with
# a single space between them. Used by the person-name rejector.
_PERSON_NAME_RE = re.compile(r"^[A-Z][a-z]+\s+[A-Z][a-z]+$")


# "first.last" handle — two dotted labels, each pure alphabetic, total
# length short, and the right-hand label does not look like a TLD
# (``hani.benhabiles``, ``mansur.ashraf``). We treat these as personal.
_PERSON_DOTTED_RE = re.compile(r"^[a-z]{2,}\.[a-z]{3,}$", re.IGNORECASE)


# --------------------------------------------------------------------------- #
# Predicates.
# --------------------------------------------------------------------------- #


def is_rejected_domain(domain: str | None) -> bool:
    """Return ``True`` for domains that must never become companies.

    Rejects ``*.github.io`` personal pages and any host whose suffix is
    in :data:`_REJECTED_SUFFIXES`. Empty / ``None`` inputs are *not*
    rejected here — callers must use their own null check.
    """
    if not domain:
        return False
    host = domain.strip().lower().removeprefix("www.")
    if not host:
        return False
    for suffix in _REJECTED_SUFFIXES:
        if host == suffix or host.endswith(f".{suffix}"):
            return True
    return False


def is_person_domain_like(value: str | None) -> bool:
    """Return ``True`` iff ``value`` looks like a personal handle.

    Catches two shapes:

    * ``first.last`` with no TLD (``hani.benhabiles``, ``manish.gill``)
      — two dotted alphabetic labels where the right side is not a
      valid TLD.
    * ``First Last`` Title-case pair (``Hani Benhabiles``) — the
      conf_speaker adapter's raw_text prefix before the em-dash.
    """
    if not value:
        return False
    v = value.strip()
    if not v:
        return False
    # Dotted handle — reject unless the right-hand label looks like a
    # legitimate TLD (two-plus alpha chars, no digits).
    if "." in v and _PERSON_DOTTED_RE.match(v):
        tld = v.rsplit(".", 1)[-1].lower()
        # Known TLD suffixes survive; anything else is a person handle.
        if tld not in {
            "com",
            "net",
            "org",
            "io",
            "ai",
            "co",
            "dev",
            "app",
            "tech",
            "xyz",
            "run",
            "me",
            "us",
            "uk",
            "de",
            "fr",
        }:
            return True
    # "First Last" title-case pair in the raw text, no domain chars.
    return bool("." not in v and _PERSON_NAME_RE.match(v))


# --------------------------------------------------------------------------- #
# Domain → canonical-name pipeline.
# --------------------------------------------------------------------------- #


def _split_ats_slug(host: str) -> str | None:
    """Return the tenant slug when ``host`` sits behind a known ATS.

    ``acme-inc.greenhouse.io`` → ``acme-inc``. Multi-label sub-domains
    collapse to their left-most label — ``foo.bar.workable.com`` →
    ``foo``. Returns ``None`` when ``host`` is not an ATS tenant.
    """
    for ats in _ATS_HOSTS:
        if host == ats:
            return None  # Bare ATS host is not a company.
        if host.endswith(f".{ats}"):
            # Strip the ATS suffix to get the tenant sub-domain.
            prefix = host[: -len(ats) - 1]
            # Drop any extra sub-labels — keep the right-most label
            # before the ATS host, which is the tenant slug.
            return prefix.rsplit(".", 1)[-1]
    return None


def _titlecase_slug(slug: str) -> str:
    """Convert ``acme-inc`` / ``airspace-intelligence`` to Title-Case.

    Splits on ``-`` and ``_``, applies the :data:`_BRAND_TITLECASE`
    exception table for well-known brand casings, and joins with a
    single space. Empty / whitespace input returns an empty string.
    """
    slug = slug.strip().strip("-_ ")
    if not slug:
        return ""
    # Drop a trailing ``-\d+`` suffix (Teamtailor / some Workable
    # tenants stamp a numeric tenant id onto the slug).
    slug = _NUMERIC_SUFFIX_RE.sub("", slug)
    # Single-word shortcut: check the brand exceptions first.
    lower = slug.lower()
    if lower in _BRAND_TITLECASE:
        return _BRAND_TITLECASE[lower]
    parts = re.split(r"[-_\s]+", slug)
    titled: list[str] = []
    for part in parts:
        if not part:
            continue
        key = part.lower()
        titled.append(_BRAND_TITLECASE.get(key, part.capitalize()))
    return " ".join(titled)


def canonical_name_from_domain(domain: str | None) -> str | None:
    """Derive a human-readable company name from a raw domain.

    The algorithm:

    1. Reject empty / invalid input. Return ``None`` when
       :func:`is_rejected_domain` matches (github.io personal pages).
    2. Strip scheme / port / path if a URL slipped through.
    3. Recognise known ATS hosts and extract the tenant slug from the
       sub-domain (``sumble-inc.workable.com`` → ``sumble-inc``).
    4. Otherwise pop noise sub-domain labels (``www``, ``careers``,
       ``ats`` …) from the left and use the remaining second-level
       label as the canonical name source.
    5. Title-case the slug, splitting on ``-``/``_``, consulting the
       brand-exception table for cases like ``TestGorilla``.

    Returns ``None`` when the domain is rejected or yields no usable
    slug (single-label hosts like ``localhost`` have no TLD to strip
    and fall through).
    """
    if not domain:
        return None
    host = domain.strip().lower()
    # Strip a scheme prefix if callers handed us a URL by mistake.
    if "://" in host:
        host = host.split("://", 1)[1]
    # Drop path / query / fragment.
    for sep in ("/", "?", "#"):
        if sep in host:
            host = host.split(sep, 1)[0]
    # Drop port.
    host = host.split(":", 1)[0].strip(".")
    if not host:
        return None
    if is_rejected_domain(host):
        return None

    # ATS host? Pull the tenant slug out of the sub-domain.
    ats_slug = _split_ats_slug(host)
    if ats_slug:
        name = _titlecase_slug(ats_slug)
        return name or None

    # Generic path: peel noise sub-domains off the left.
    labels = host.split(".")
    # Need at least ``<label>.<tld>`` to extract anything meaningful.
    if len(labels) < 2:
        return None
    while len(labels) > 2 and labels[0] in _NOISE_SUBDOMAINS:
        labels.pop(0)
    # After stripping, the second-level label is the canonical name.
    # ``labels == [sld, tld, ...]`` — take the left-most remaining
    # label. For multi-label TLDs (``example.co.uk``) the SLD still
    # sits at index 0 after noise stripping because we only peeled
    # noise-list members.
    slug = labels[0]
    # Defensive: if the picked slug is still in the noise set (two
    # noise labels in a row, e.g. ``www.careers.foo.com``), strip
    # them too — we preserve an SLD that happens to coincide with a
    # noise token only when it's the very last label before the TLD.
    while len(labels) > 2 and slug in _NOISE_SUBDOMAINS:
        labels.pop(0)
        slug = labels[0]
    name = _titlecase_slug(slug)
    return name or None


# --------------------------------------------------------------------------- #
# Signal → canonical-name pipeline.
# --------------------------------------------------------------------------- #


def _first_company_entity(
    entities: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """Return the first ``entity_mentions`` row of kind ``company``."""
    for ent in entities or []:
        if not isinstance(ent, dict):
            continue
        if ent.get("kind") == "company" and (ent.get("name") or ent.get("domain")):
            return ent
    return None


def canonical_name_from_signal(signal: AgentSignal) -> str | None:
    """Return the best canonical name for ``signal``.

    Preference order:

    1. ``signal.meta_['company_name']`` or ``signal.meta_['organization']``
       — adapters like ``yc_batch`` / ``funding_rss`` stamp a verbatim
       name there. This is the highest-fidelity source.
    2. First ``entity_mentions[*]`` of ``kind == 'company'``: use its
       ``name`` when present, otherwise derive from its ``domain``.
    3. Domain sniff from ``signal.url`` through
       :func:`canonical_name_from_domain`.

    Returns ``None`` when nothing usable is found — callers should
    treat that as "do not mint a company row for this signal".
    """
    meta = signal.meta_ or {}
    name = meta.get("company_name") or meta.get("organization")
    if isinstance(name, str) and name.strip():
        return name.strip()[:300]

    entity = _first_company_entity(signal.entity_mentions)
    if entity is not None:
        ent_name = entity.get("name")
        if isinstance(ent_name, str) and ent_name.strip():
            return ent_name.strip()[:300]
        ent_domain = entity.get("domain")
        if isinstance(ent_domain, str) and ent_domain.strip():
            cand = canonical_name_from_domain(ent_domain)
            if cand:
                return cand

    if signal.url:
        # Extract host then feed to the domain algorithm.
        url = signal.url.strip()
        host = url
        if "://" in host:
            host = host.split("://", 1)[1]
        host = host.split("/", 1)[0].split("?", 1)[0]
        return canonical_name_from_domain(host)
    return None


__all__ = (
    "canonical_name_from_domain",
    "canonical_name_from_signal",
    "is_person_domain_like",
    "is_rejected_domain",
)
