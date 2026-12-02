"""Signal → Company entity resolution + §4.3 expansion rules (A-10).

Blueprint §4.2 defines a five-step deterministic pipeline that maps a
freeform :class:`AgentSignal` onto a :class:`AgentCompany` row:

1. **Exact domain** — regex out a ``.tld`` from ``raw_text`` / ``url``;
   ``Company WHERE domain=?``. On miss, upsert a new dormant company at
   ``hiring_probability=0.3``.
2. **Alias / canonical name** — case-insensitive / whitespace-trimmed
   against ``Company.aliases`` + ``Company.name_canonical``.
3. **Structured extraction** — when the adapter supplies a canonical
   ``company_name`` / ``domain`` inside ``entity_mentions`` (``yc_batch``,
   ``funding_rss``, ``conf_speaker``), honour it verbatim.
4. **RapidFuzz ≥ 92** — ``token_set_ratio`` between ``raw_text`` and
   ``name_canonical`` / each alias; the first row ≥ 92 wins.
5. **``classify_signal`` probe** — the only LLM hop. Verdict
   ``company_domain`` upserts; ``ambiguous`` / ``not_hiring_signal``
   mark the signal consumed without mutating the graph.

§4.3 expansion rules are **pure Python** — this module compiles the
plan rules into Python callables and evaluates them against each
resolved ``(company, signal)`` pair. The ``classify_signal`` probe is
never invoked during rule evaluation; the test suite asserts it.

Relevance-gate integration (§7.3) is folded in at
:func:`apply_relevance_gate`. On verdict ``low`` the company is demoted
to ``dormant`` for 30 days; on ``high`` / ``medium`` it stays
``tracked``; on ``unknown`` (including the probe's default-on-error
path, §14.2) the company is left alone so a transient LLM outage never
demotes a legitimate lead.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
import logging
import re
from typing import TYPE_CHECKING, Any

from rapidfuzz import fuzz
from sqlalchemy import inspect, text

from core.agents.canonical_name import (
    canonical_name_from_domain,
    canonical_name_from_signal,
    is_person_domain_like,
    is_rejected_domain,
)
from core.agents.models import AgentCompany, AgentSignal, CompanyStatus
from core.agents.probes.schemas import ClassifySignalInput, RelevanceGateInput

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.audit_log import AuditLog
    from core.agents.boot_schemas import BootPlan
    from core.agents.probes.classify_signal import ClassifySignalProbe
    from core.agents.probes.relevance_gate import RelevanceGateProbe
    from core.llm.backends.openrouter import OpenRouterBackend


log = logging.getLogger(__name__)

# §4.2 Step 4 threshold — matches A-06's title-dedup floor.
_FUZZY_MIN_RATIO: float = 92.0

# Hit-counts baseline for §4.3 "two independent signals within 30d".
_TWO_SIGNAL_WINDOW: timedelta = timedelta(days=30)

# Default dormant-window length applied by the relevance gate on
# verdict="low" (§7.3 — "demote for 30d"). Stamped into the company's
# ``meta_`` bag as an ISO-8601 deadline so downstream ticks honour it.
_DORMANT_WINDOW: timedelta = timedelta(days=30)

# Plucks the first ``scheme://host.tld[/...]`` URL out of a string. Used
# first against ``signal.url`` and then as a fallback over ``raw_text``.
_URL_RE = re.compile(
    r"https?://([A-Za-z0-9._-]+\.[A-Za-z]{2,})(?:[/?#][^\s]*)?",
)

# Looser bare-domain sniff for text like "we just raised! foo.ai is hiring".
# Requires a dot, two or more TLD chars, and disallows underscores or spaces.
_BARE_DOMAIN_RE = re.compile(
    r"\b([a-z0-9][a-z0-9-]{0,62}(?:\.[a-z0-9][a-z0-9-]{0,62}){0,3}\.[a-z]{2,24})\b",
    re.IGNORECASE,
)

# Domains we never auto-create company rows for — social / aggregator sites
# produce false positives otherwise. Extend as needed.
_DOMAIN_BLACKLIST: frozenset[str] = frozenset(
    {
        "github.com",
        "linkedin.com",
        "twitter.com",
        "x.com",
        "ycombinator.com",
        "news.ycombinator.com",
        "techcrunch.com",
        "crunchbase.com",
        "medium.com",
        "substack.com",
    },
)


class ResolutionStep(StrEnum):
    """Which resolver step produced the outcome (§4.2)."""

    EXACT_DOMAIN = "exact_domain"
    ALIAS = "alias"
    STRUCTURED = "structured"
    FUZZY_92 = "fuzzy_92"
    LLM_PROBE = "llm_probe"
    AMBIGUOUS = "ambiguous"
    NOT_HIRING = "not_hiring_signal"


@dataclass(frozen=True, slots=True)
class ResolutionOutcome:
    """Return type of :func:`resolve_signal`.

    Attributes:
        company_id: Integer PK of the matched or created company row,
            ``None`` when the signal is ambiguous or not-hiring.
        step: Which §4.2 step produced the outcome.
        created_new_company: ``True`` iff a new ``agent_companies`` row
            was inserted as part of this call.
    """

    company_id: int | None
    step: ResolutionStep
    created_new_company: bool


# --------------------------------------------------------------------------- #
# Domain / text helpers.
# --------------------------------------------------------------------------- #


def _extract_domain(signal: AgentSignal) -> str | None:
    """Return a lowercased domain guess from ``signal.url`` or raw text."""
    if signal.url:
        m = _URL_RE.search(signal.url)
        if m:
            candidate = m.group(1).lower().strip(".")
            if candidate not in _DOMAIN_BLACKLIST and not is_rejected_domain(candidate):
                return candidate
    if signal.raw_text:
        m = _URL_RE.search(signal.raw_text)
        if m:
            candidate = m.group(1).lower().strip(".")
            if candidate not in _DOMAIN_BLACKLIST and not is_rejected_domain(candidate):
                return candidate
        # Bare-domain fallback — only when no scheme was matched.
        for bare in _BARE_DOMAIN_RE.findall(signal.raw_text):
            cand = bare.lower().strip(".")
            if "." not in cand or cand in _DOMAIN_BLACKLIST:
                continue
            # Reject single-word "words.like.these" over 3 dots.
            if cand.count(".") > 3:
                continue
            if is_rejected_domain(cand):
                continue
            # ``first.last`` handles (two alpha labels, no real TLD)
            # look like domains to the bare-domain regex. Skip them so
            # a ``conf_speaker`` / ``github_contributor`` personal
            # mention never mints a company row.
            if is_person_domain_like(cand):
                continue
            return cand
    return None


def _signal_is_person_only(signal: AgentSignal) -> bool:
    """Return ``True`` when the signal is a personal mention, not a company.

    Triggered when (a) the signal has no scheme://host.tld URL, (b) the
    ``entity_mentions`` list does not carry a ``kind='company'`` row
    with a real ``domain``, and (c) one of the person heuristics fires
    on ``raw_text`` or the first ``entity_mentions`` entry.
    """
    # A real URL with a parse-able host dismisses the heuristic — the
    # signal is anchored to a domain, not a person.
    if signal.url and _URL_RE.search(signal.url):
        return False
    mentions = signal.entity_mentions or []
    for ent in mentions:
        if not isinstance(ent, dict):
            continue
        if ent.get("kind") == "company":
            domain = ent.get("domain")
            if isinstance(domain, str) and domain.strip():
                # Company-anchored mention with a domain — not a person.
                return False
    # No company-domain anchor. Check the raw_text + first entity shape.
    raw = (signal.raw_text or "").strip()
    if is_person_domain_like(raw):
        return True
    first = mentions[0] if mentions else None
    if isinstance(first, dict):
        kind = first.get("kind")
        name = first.get("name")
        if kind in {"person", "handle"} and isinstance(name, str):
            # Only declare "person-only" when no company name is also
            # listed — conf_speaker signals carry BOTH the person and
            # the affiliation, and the resolver should still mint the
            # company from the affiliation side.
            has_company = any(
                isinstance(m, dict)
                and m.get("kind") == "company"
                and isinstance(m.get("name"), str)
                and m.get("name").strip()
                for m in mentions
            )
            if not has_company and is_person_domain_like(name):
                return True
    return False


def _normalize_name(name: str) -> str:
    """Lowercase + collapse internal whitespace — used by alias compare."""
    return re.sub(r"\s+", " ", name.strip().lower())


async def _load_company(
    session: AsyncSession,
    company_id: int,
) -> AgentCompany | None:
    """Return the ``AgentCompany`` row for ``company_id`` or ``None``."""
    row = await session.execute(
        text(
            "SELECT id, uuid, name_canonical, domain, aliases, ats, "
            "careers_url, discovered_via, hiring_probability, status, "
            "first_seen_ts, last_probed_ts, metadata, created_at, "
            "updated_at FROM agent_companies WHERE id = :id",
        ),
        {"id": company_id},
    )
    mapping = row.mappings().first()
    if mapping is None:
        return None
    return AgentCompany(**dict(mapping))


# --------------------------------------------------------------------------- #
# Resolution steps.
# --------------------------------------------------------------------------- #


async def _step1_exact_domain(
    signal: AgentSignal,
    session: AsyncSession,
) -> tuple[AgentCompany | None, bool, str | None]:
    """Step 1. Return (company, created_new, extracted_domain).

    Creates a new dormant company at ``hp=0.3`` when a domain is
    present but no row exists. Returns ``(None, False, None)`` when no
    domain can be extracted at all.

    Signal-level metadata (``meta_['company_name']`` / adapter-stamped
    ``entity_mentions``) wins over the domain-derived name, so an
    ``ats.rippling.com`` URL still lands as "Rippling" when the
    adapter supplied "Rippling" verbatim upstream.
    """
    domain = _extract_domain(signal)
    if not domain:
        return None, False, None
    preferred_name = canonical_name_from_signal(signal)
    company, created = await _upsert_by_domain(
        domain,
        preferred_name,
        signal.source_channel,
        session,
    )
    return company, created, domain


async def _step2_alias(
    signal: AgentSignal,
    session: AsyncSession,
) -> AgentCompany | None:
    """Step 2. Case-insensitive match on ``aliases`` + ``name_canonical``."""
    raw = _normalize_name(signal.raw_text or "")
    if not raw:
        return None
    # Pull all candidate companies — scales fine until >~10k companies,
    # at which point an inverted alias index should land. We avoid that
    # complexity in v1.
    result = await session.execute(
        text(
            "SELECT id, name_canonical, aliases FROM agent_companies",
        ),
    )
    for row in result.mappings().all():
        canonical = _normalize_name(row["name_canonical"] or "")
        if canonical and canonical in raw:
            return await _load_company(session, int(row["id"]))
        for alias in row["aliases"] or []:
            norm = _normalize_name(alias)
            if norm and norm in raw:
                return await _load_company(session, int(row["id"]))
    return None


_TRUSTED_STRUCTURED_CHANNELS: frozenset[str] = frozenset(
    {"yc_batch", "funding_rss", "conf_speaker"},
)


def _pluck_structured_entity(
    entities: list[dict[str, Any]],
) -> tuple[str | None, str | None]:
    """Pull the first ``(domain, name)`` pair from ``entity_mentions``."""
    domain: str | None = None
    name: str | None = None
    for entity in entities or []:
        if not isinstance(entity, dict):
            continue
        if not domain and entity.get("domain"):
            domain = str(entity["domain"]).strip().lower() or None
        if not name and entity.get("company_name"):
            name = str(entity["company_name"]).strip() or None
        if not name and entity.get("kind") == "company" and entity.get("name"):
            name = str(entity["name"]).strip() or None
    return domain, name


async def _upsert_by_domain(
    domain: str,
    name: str | None,
    source_channel: str,
    session: AsyncSession,
) -> tuple[AgentCompany, bool]:
    """Return ``(company, created)`` for ``domain``; mint dormant on miss."""
    row = await session.execute(
        text("SELECT id FROM agent_companies WHERE domain = :d LIMIT 1"),
        {"d": domain},
    )
    existing = row.first()
    if existing is not None:
        company = await _load_company(session, int(existing.id))
        assert company is not None
        return company, False
    # Canonical name derivation — strip noise sub-domains, recognise
    # ATS hosts, Title-Case the slug. Falls back to the raw second-
    # level label on unusual inputs. Explicit ``name`` from an adapter
    # wins whenever it's provided.
    canonical = (
        name
        or canonical_name_from_domain(domain)
        or (domain.split(".", 1)[0].capitalize())
    )
    company = AgentCompany(
        name_canonical=canonical,
        domain=domain,
        hiring_probability=0.3,
        status=CompanyStatus.DORMANT,
        discovered_via=source_channel,
    )
    session.add(company)
    await session.flush()
    return company, True


async def _match_by_name(
    name: str,
    session: AsyncSession,
) -> AgentCompany | None:
    """Exact canonical / alias match on a plucked company name."""
    norm = _normalize_name(name)
    result = await session.execute(
        text("SELECT id, name_canonical, aliases FROM agent_companies"),
    )
    for row in result.mappings().all():
        if _normalize_name(row["name_canonical"]) == norm:
            return await _load_company(session, int(row["id"]))
        for alias in row["aliases"] or []:
            if _normalize_name(alias) == norm:
                return await _load_company(session, int(row["id"]))
    return None


async def _step3_structured(
    signal: AgentSignal,
    session: AsyncSession,
) -> tuple[AgentCompany | None, bool]:
    """Step 3. Adapter-supplied ``domain`` / ``company_name`` trust lane."""
    if signal.source_channel not in _TRUSTED_STRUCTURED_CHANNELS:
        return None, False
    domain, name = _pluck_structured_entity(signal.entity_mentions or [])
    if domain:
        company, created = await _upsert_by_domain(
            domain,
            name,
            signal.source_channel,
            session,
        )
        return company, created
    if name:
        return await _match_by_name(name, session), False
    return None, False


async def _step4_fuzzy(
    signal: AgentSignal,
    session: AsyncSession,
) -> AgentCompany | None:
    """Step 4. ``token_set_ratio`` ≥ 92 against canonical + aliases."""
    raw = signal.raw_text or ""
    if not raw.strip():
        return None
    result = await session.execute(
        text(
            "SELECT id, name_canonical, aliases FROM agent_companies",
        ),
    )
    for row in result.mappings().all():
        candidates: list[str] = [row["name_canonical"] or ""]
        candidates.extend(row["aliases"] or [])
        for cand in candidates:
            if not cand:
                continue
            ratio = float(fuzz.token_set_ratio(raw, cand))
            if ratio >= _FUZZY_MIN_RATIO:
                return await _load_company(session, int(row["id"]))
    return None


async def _step5_probe(
    signal: AgentSignal,
    *,
    classify_probe: ClassifySignalProbe,
    backend: OpenRouterBackend,
    session: AsyncSession,
    audit: AuditLog | None,
) -> tuple[AgentCompany | None, bool, ResolutionStep]:
    """Step 5. Optional LLM fallback — returns (company, created, step)."""
    inputs = ClassifySignalInput(
        raw_text=(signal.raw_text or "")[:4000],
        channel_hint=signal.source_channel or "unknown",
    )
    out = await classify_probe(
        inputs=inputs,
        backend=backend,
        session=session,
        audit=audit,
    )
    if out.verdict == "company_domain" and out.domain:
        domain = out.domain.strip().lower()
        company, created = await _upsert_by_domain(
            domain,
            None,
            signal.source_channel,
            session,
        )
        return company, created, ResolutionStep.LLM_PROBE
    if out.verdict == "ambiguous":
        return None, False, ResolutionStep.AMBIGUOUS
    return None, False, ResolutionStep.NOT_HIRING


# --------------------------------------------------------------------------- #
# Public entrypoint.
# --------------------------------------------------------------------------- #


async def resolve_signal(
    signal: AgentSignal,
    *,
    session: AsyncSession,
    plan: BootPlan | None = None,
    classify_probe: ClassifySignalProbe | None = None,
    backend: OpenRouterBackend | None = None,
    audit: AuditLog | None = None,
) -> ResolutionOutcome:
    """Resolve ``signal`` to a company row, exhausting §4.2 steps 1-5.

    Always sets ``signal.consumed_ts`` and records the outcome under
    ``signal.meta_['resolution_outcome']`` before returning.

    Args:
        signal: mutated in place — ``consumed_ts`` and ``meta_`` updated.
        session: caller-owned async session; this function flushes but
            never commits.
        plan: ``BootPlan`` from A-07. Reserved for future gating on
            ``expansion_rules`` etc.; unused by the resolver itself.
        classify_probe: optional A-08 probe. When ``None``, steps 1-4
            decide; unresolved signals produce an ``AMBIGUOUS`` outcome.
        backend: ``OpenRouterBackend`` for the probe. Required when
            ``classify_probe`` is passed.
        audit: optional :class:`AuditLog` forwarded to the probe.

    Returns:
        A :class:`ResolutionOutcome` describing the match.
    """
    created = False
    step = ResolutionStep.AMBIGUOUS
    company: AgentCompany | None = None

    # Person-mention gate. conf_speaker / github_contributor signals can
    # land with a raw_text / entity_mention shaped like a personal handle
    # (``hani.benhabiles``, ``Mansur Ashraf``). Without this gate the
    # bare-domain regex would accept ``first.last`` as a domain and mint
    # a company row named "Hani" — garbage that bloats /agent/companies.
    if _signal_is_person_only(signal):
        return await _finalise_skip(
            signal,
            session,
            step=ResolutionStep.AMBIGUOUS,
        )

    company, created, _ = await _step1_exact_domain(signal, session)
    if company is not None:
        step = ResolutionStep.EXACT_DOMAIN
    else:
        company = await _step2_alias(signal, session)
        if company is not None:
            step = ResolutionStep.ALIAS

    if company is None:
        company, created = await _step3_structured(signal, session)
        if company is not None:
            step = ResolutionStep.STRUCTURED

    if company is None:
        company = await _step4_fuzzy(signal, session)
        if company is not None:
            step = ResolutionStep.FUZZY_92

    if company is None and classify_probe is not None and backend is not None:
        company, created, step = await _step5_probe(
            signal,
            classify_probe=classify_probe,
            backend=backend,
            session=session,
            audit=audit,
        )

    return await _finalise_outcome(
        signal,
        session,
        company=company,
        step=step,
        created=created,
    )


async def _finalise_outcome(
    signal: AgentSignal,
    session: AsyncSession,
    *,
    company: AgentCompany | None,
    step: ResolutionStep,
    created: bool,
) -> ResolutionOutcome:
    """Stamp ``consumed_ts`` + resolution metadata and return the outcome.

    The ``agent_signals`` row is append-only per §1.3.3 — the DB trigger
    rejects any UPDATE that changes a column other than ``consumed_ts``
    — so only ``consumed_ts`` is flushed here. The resolution outcome
    is mirrored onto ``signal.meta_`` via direct state-dict mutation so
    SQLAlchemy's change tracker never sees the update and the trigger
    stays quiet.
    """
    signal.consumed_ts = datetime.now(UTC)
    await session.flush()

    meta = dict(signal.meta_ or {})
    meta["resolution_outcome"] = step.value
    if company is not None and company.id is not None:
        meta["resolved_company_id"] = int(company.id)
    insp = inspect(signal)
    insp.dict["meta_"] = meta
    insp.committed_state.pop("meta_", None)

    return ResolutionOutcome(
        company_id=int(company.id) if company and company.id is not None else None,
        step=step,
        created_new_company=created,
    )


async def _finalise_skip(
    signal: AgentSignal,
    session: AsyncSession,
    *,
    step: ResolutionStep,
) -> ResolutionOutcome:
    """Short-circuit path for person-only signals — no company mint."""
    return await _finalise_outcome(
        signal,
        session,
        company=None,
        step=step,
        created=False,
    )


# --------------------------------------------------------------------------- #
# §4.3 expansion rules — pure Python, no LLM.
# --------------------------------------------------------------------------- #


_SERIES_A_PLUS: frozenset[str] = frozenset(
    {
        "series_a",
        "series_b",
        "series_c",
        "series_d",
        "series_e",
        "series a",
        "series b",
        "series c",
        "series d",
        "series e",
    },
)

# §4.3 Rule C — channels whose signals are curated enough to auto-promote
# a resolved company without waiting for a funding or duplicate-signal
# corroboration. Blueprint §4.1 pins these at strength ≥ 0.80.
_CURATED_CHANNELS: frozenset[str] = frozenset(
    {"yc_batch", "hn_who_hiring", "conf_speaker"},
)


def _is_series_a_plus(round_label: str | None) -> bool:
    """Return ``True`` iff ``round_label`` is Series A or later."""
    if not round_label:
        return False
    norm = round_label.strip().lower().replace(" ", "_")
    return norm in _SERIES_A_PLUS or any(
        norm.startswith(prefix) for prefix in _SERIES_A_PLUS
    )


def _target_sectors(plan: BootPlan | None) -> set[str]:
    """Pull ``target_sectors`` out of the plan's negative / positive filters.

    The blueprint stores sectors on the candidate profile TOML; boot
    rewriter surfaces them via ``NegativeFilter(kind='target_sectors')``
    when positive. Fall back to an empty set when the plan is absent.
    """
    sectors: set[str] = set()
    if plan is None:
        return sectors
    for nf in getattr(plan, "negative_filters", []) or []:
        if getattr(nf, "kind", "") == "target_sectors":
            for pattern in getattr(nf, "patterns", []) or []:
                sectors.add(pattern.strip().lower())
    return sectors


async def apply_expansion_rules(
    company: AgentCompany,
    signal: AgentSignal,
    plan: BootPlan | None,
    session: AsyncSession,
) -> None:
    """Apply §4.3 deterministic rules to ``(company, signal)``.

    Pure Python. No LLM. Mutates ``company`` in place and flushes.

    Rule A — *funding_rss series_a+ in target sector*:
        When the signal's channel is ``funding_rss``, the
        ``round`` in ``meta_`` is Series A or later, and the sector
        is in the plan's ``target_sectors``, bump
        ``hiring_probability = max(existing, 0.7)`` and transition
        dormant companies to ``tracked``.

    Rule B — *two independent signals within 30 d*:
        When the company is referenced by at least two distinct
        signals in the past 30 days, set
        ``hiring_probability = 0.85`` and ``status = 'tracked'``.
        Matched deterministically against persisted columns
        (``entity_mentions[*].domain`` + ``url`` host) since
        ``agent_signals.metadata`` is append-only (§1.3.3 trigger)
        and cannot be back-stamped with a ``resolved_company_id``.

    Rule C — *curated channel auto-promote*:
        When the triggering signal came from a curated channel
        (``yc_batch``, ``hn_who_hiring``, ``conf_speaker``), bump
        ``hiring_probability = max(existing, 0.5)`` and transition
        dormant companies to ``tracked``. Those channels are
        human-curated enough to warrant promotion without waiting
        for a funding signal — the alternative is 0-tracked status
        boards while 100+ real leads rot at ``hp=0.3``.

    Args:
        company: loaded :class:`AgentCompany`; mutated in place.
        signal: the triggering signal; its ``meta_`` informs Rule A.
        plan: ``BootPlan`` — provides ``target_sectors``. May be ``None``.
        session: caller-owned async session.
    """
    sig_meta = signal.meta_ or {}

    # Rule A — funding_rss + series_a+ + target sector.
    if signal.source_channel == "funding_rss":
        round_label = sig_meta.get("round") or sig_meta.get("stage")
        sector = (sig_meta.get("sector") or "").strip().lower()
        target = _target_sectors(plan)
        if _is_series_a_plus(round_label) and (not target or sector in target):
            company.hiring_probability = max(
                float(company.hiring_probability or 0.0),
                0.7,
            )
            if company.status == CompanyStatus.DORMANT:
                company.status = CompanyStatus.TRACKED

    # Rule B — two independent signals within 30 d. Matched against
    # columns written at INSERT time so the §1.3.3 append-only trigger
    # on ``agent_signals.metadata`` doesn't block the corroboration path.
    cutoff = datetime.now(UTC) - _TWO_SIGNAL_WINDOW
    count = await _count_corroborating_signals(company, cutoff, session)
    if count >= 2:
        company.hiring_probability = max(
            float(company.hiring_probability or 0.0),
            0.85,
        )
        company.status = CompanyStatus.TRACKED

    # Rule C — curated-channel auto-promote. Fires only when the
    # triggering signal itself came from a curated source, which the
    # blueprint §4.1 already rates at strength ≥ 0.80.
    if signal.source_channel in _CURATED_CHANNELS:
        company.hiring_probability = max(
            float(company.hiring_probability or 0.0),
            0.5,
        )
        if company.status == CompanyStatus.DORMANT:
            company.status = CompanyStatus.TRACKED

    # Clamp and stamp.
    company.hiring_probability = min(
        max(float(company.hiring_probability), 0.0),
        1.0,
    )
    company.updated_at = datetime.now(UTC)
    session.add(company)
    await session.flush()


async def _count_corroborating_signals(
    company: AgentCompany,
    cutoff: datetime,
    session: AsyncSession,
) -> int:
    """Count distinct signals within ``cutoff`` that resolve to ``company``.

    Uses a deterministic match against columns written at INSERT time:

    * ``(metadata ->> 'resolved_company_id')::bigint`` — stamped by
      historical inserts (kept for backward compat with tests that
      write ``resolved_company_id`` into ``meta`` directly on row
      construction, which bypasses the UPDATE trigger).
    * ``entity_mentions @> [{"domain": <company.domain>}]`` — adapters
      like ``yc_batch`` / ``funding_rss`` stamp the canonical domain
      into ``entity_mentions`` at crawl time.
    * ``url ILIKE '%<domain>%'`` — catches raw signal URLs that point
      at the company's domain (HN "who is hiring" comments linking to
      ``company.com/careers``).

    The three clauses are OR'd together; ``COUNT(DISTINCT id)`` over
    the union gives the §4.3 "two independent signals" count.
    """
    if company.id is None:
        return 0
    domain = (company.domain or "").strip().lower()
    row = await session.execute(
        text(
            """
            SELECT COUNT(DISTINCT id) AS n
              FROM agent_signals
             WHERE observed_ts >= :cutoff
               AND (
                     (metadata ->> 'resolved_company_id')::bigint = :cid
                  OR (
                       :domain <> ''
                       AND entity_mentions @> jsonb_build_array(
                             jsonb_build_object('domain', :domain)
                           )
                     )
                  OR (
                       :domain <> ''
                       AND url IS NOT NULL
                       AND lower(url) LIKE :domain_like
                     )
                   )
            """,
        ),
        {
            "cutoff": cutoff,
            "cid": company.id,
            "domain": domain,
            "domain_like": f"%{domain}%" if domain else "",
        },
    )
    return int((row.first() or (0,)).n or 0)


# --------------------------------------------------------------------------- #
# Relevance-gate integration (§7.3, §14.2).
# --------------------------------------------------------------------------- #


async def apply_relevance_gate(
    company: AgentCompany,
    profile: dict[str, Any],
    *,
    relevance_probe: RelevanceGateProbe,
    backend: OpenRouterBackend,
    session: AsyncSession,
    audit: AuditLog | None = None,
) -> str:
    """Post-expansion tiebreaker: keep / demote / defer ``company``.

    Returns the verdict returned by the probe. Mutations:

    * ``low`` → ``status = 'dormant'`` with a 30-day dormant deadline
      stamped at ``meta_['dormant_until']``.
    * ``high`` / ``medium`` → no-op (caller may already have set
      ``tracked`` during expansion).
    * ``unknown`` → no-op. Blueprint §14.2 pins this: the probe's
      default-on-error returns ``"unknown"`` so a probe outage never
      demotes a legitimate lead.

    Args:
        company: :class:`AgentCompany` already resolved / promoted.
        profile: candidate profile dict; uses ``target_sectors`` +
            ``core_stack`` when present.
        relevance_probe: A-08 :class:`RelevanceGateProbe`.
        backend: shared ``OpenRouterBackend``.
        session: caller-owned async session; flushed, never committed.
        audit: optional :class:`AuditLog` forwarded to the probe.
    """
    blurb = ""
    if isinstance(company.meta_, dict):
        blurb = str(company.meta_.get("blurb") or "")[:1000]
    inputs = RelevanceGateInput(
        company_name=company.name_canonical,
        company_domain=company.domain,
        blurb=blurb,
        target_sectors=list(profile.get("target_sectors") or []),
        core_stack=list(profile.get("core_stack") or []),
    )
    out = await relevance_probe(
        inputs=inputs,
        backend=backend,
        session=session,
        audit=audit,
    )

    if out.verdict == "low":
        company.status = CompanyStatus.DORMANT
        meta = dict(company.meta_ or {})
        meta["dormant_until"] = (datetime.now(UTC) + _DORMANT_WINDOW).isoformat()
        meta["relevance_verdict"] = "low"
        company.meta_ = meta
        company.updated_at = datetime.now(UTC)
        session.add(company)
        await session.flush()
    # high / medium / unknown: no-op. Blueprint §14.2 — never default to
    # "high" on probe error, and never demote on "unknown".

    return out.verdict


__all__ = (
    "ResolutionOutcome",
    "ResolutionStep",
    "apply_expansion_rules",
    "apply_relevance_gate",
    "resolve_signal",
)
