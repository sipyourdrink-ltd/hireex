"""Boot-decomposition probe — one-shot §2 plan with cached SHA-256 key.

Turns the user's ``candidate_profile + search_queries`` TOML dicts into
a :class:`BootPlan` via a single ``OpenRouterBackend.complete_chain``
call. Results are cached in ``agent_probes`` keyed by
``(kind='boot_decomposition', input_hash)`` so every re-boot with an
identical profile skips the LLM entirely.

Post-LLM the probe runs a deterministic merge pass: it guarantees the
returned plan carries the full ladder of seed queries from
``search_queries.toml``, the built-in signal channels, the two
§2 default expansion rules, and a ``title_blacklist`` sourced from the
profile's dealbreakers. On :class:`AllTiersExhausted`, a deterministic
fallback is synthesized from the profile alone and an audit entry
``boot_decomposition_fallback_deterministic`` is written.

Prompt file is reloaded per call (ADR-001).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import time
from typing import Any, ClassVar, cast
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.agents.audit import canonical_form
from core.agents.audit_log import AuditLog
from core.agents.boot_schemas import (
    BootInputs,
    BootPlan,
    ExpansionRule,
    NegativeFilter,
    SeedQuery,
    SignalChannelSpec,
)
from core.agents.models import AgentProbe, ProbeKind
from core.agents.probes.base import Probe
from core.llm.backends.openrouter import AllTiersExhausted, OpenRouterBackend

# --------------------------------------------------------------------------- #
# Deterministic defaults (blueprint §2).
# --------------------------------------------------------------------------- #

# Built-in signal channels (§2) — one entry per registered signal
# adapter. Poll frequencies follow the blueprint sample JSON verbatim.
_DEFAULT_SIGNAL_CHANNELS: tuple[SignalChannelSpec, ...] = (
    SignalChannelSpec(
        kind="funding_rss",
        poll_freq="daily",
        filter="series_a+,sector in [ai,devtools,legaltech]",
    ),
    SignalChannelSpec(kind="hn_who_hiring", poll_freq="monthly"),
)
_SUPPORTED_SIGNAL_KINDS: frozenset[str] = frozenset(
    spec.kind for spec in _DEFAULT_SIGNAL_CHANNELS
)

# Seed queries run through the gated web-search tool (see
# ``core.agents.dispatch_fire_query``); ``web`` is its canonical channel.
_SEED_QUERY_CHANNEL = "web"

# Two blueprint §2 expansion rules — quoted verbatim from the spec.
_DEFAULT_EXPANSION_RULES: tuple[ExpansionRule, ...] = (
    ExpansionRule(
        trigger="Company raised Series A+ AND sector in {ai,legaltech}",
        action="promote to tracked, set hiring_probability=0.7",
    ),
    ExpansionRule(
        trigger="Company appears in two independent signals within 30d",
        action="promote to tracked, set hiring_probability=0.85",
    ),
)

# Cache TTL — §2 says "cached by sha256 for life" but agent config
# doctrine is 30 days to catch sector drift without manual intervention.
_CACHE_TTL_DAYS = 30

# Tier ladders to mine out of ``config/search_queries.toml``. Order is
# deterministic so the merge output is stable across boots.
_LADDER_KEYS: tuple[str, ...] = (
    "tier1_direct_hit",
    "tier2_proximal",
    "tier3_domain_wedge",
    "tier4_adjacent",
)


def _prompt_path() -> Path:
    """Resolve the prompt file relative to the repository root.

    The probe lives in ``core/agents/probes/``, so the prompt is three
    levels up, under ``prompts/`` at the repository root. Tests monkeypatch
    :attr:`BootDecompositionProbe.prompt_file` when they need to pin a
    fixture prompt.
    """
    return (
        Path(__file__).resolve().parents[3]
        / "prompts"
        / ("agent_boot_decomposition.md")
    )


class BootDecompositionProbe(Probe):
    """One-shot boot-plan decomposition (§2).

    Cache-first; LLM-second; deterministic fallback on AllTiersExhausted.
    """

    kind: ClassVar[str] = "boot_decomposition"
    max_output_tokens: ClassVar[int] = 4000
    prompt_file: ClassVar[str] = "prompts/agent_boot_decomposition.md"
    # Wall-clock cap on the boot LLM round-trip. Five fallback tiers with
    # their own 60 s httpx timeouts and tenacity retries can blow past
    # ten minutes on a flaky upstream; a blocked boot leaves the UI
    # "Running" with an empty queue forever. Missing the wall = same as
    # AllTiersExhausted = deterministic fallback + audit row.
    BOOT_WALL_SECONDS: ClassVar[float] = 60.0

    def cache_key(self, inputs: BootInputs) -> str:  # type: ignore[override]
        """Return ``sha256(canonical_form(inputs.model_dump()))`` hex."""
        payload = inputs.model_dump(mode="json")
        return sha256(canonical_form(payload)).hexdigest()

    async def __call__(  # type: ignore[override]
        self,
        *,
        inputs: BootInputs,
        backend: OpenRouterBackend,
        session: AsyncSession | None = None,
        session_factory: Any | None = None,
        audit: AuditLog | None = None,
    ) -> BootPlan:
        """Run the boot decomposition.

        Pass ``session_factory`` (preferred, production) or ``session``
        (unit-test path). ``session_factory`` yields fresh short-lived
        sessions around the cache lookup and the write-back so the
        60-second LLM wait never holds an asyncpg connection long enough
        to land in the pool's recycle window.

        Args:
            inputs: Frozen candidate_profile + search_queries dicts.
            backend: Provider-fallback chain for the LLM call.
            session: Pre-opened DB session (legacy / unit-test path).
                Used for BOTH cache-read and write-back — only safe
                for fast scenarios where no LLM await spans the txn.
            session_factory: Preferred production path — a callable
                returning a fresh :class:`AsyncSession` on each call
                (typically ``core.db.engine.get_session``). Keeps DB
                connections out of the LLM await entirely.
            audit: Optional HMAC audit writer for the fallback path.

        Returns:
            Deterministically-merged :class:`BootPlan`.
        """
        key = self.cache_key(inputs)
        if session is None and session_factory is None:
            msg = "BootDecompositionProbe requires session or session_factory"
            raise TypeError(msg)

        # ---- phase 1: cache lookup in a short-lived session ----------
        if session_factory is not None:
            async with session_factory() as cache_session:
                cached = await self._lookup_cache(cache_session, key)
        else:
            assert session is not None
            cached = await self._lookup_cache(session, key)
        if cached is not None:
            return cached

        # ---- phase 2: LLM call — NO session held ---------------------
        prompt = self._render_prompt(inputs)
        started = time.perf_counter()
        try:
            # Hard wall-clock cap on the LLM boot round-trip so the UI
            # "Start pipeline" button never stalls the coordinator for
            # ten-plus minutes on a flaky upstream. Missing the wall
            # lands on the deterministic-fallback path, same as any
            # other AllTiersExhausted.
            raw = await asyncio.wait_for(
                backend.complete_chain(
                    prompt=prompt,
                    response_model=BootPlan,
                ),
                timeout=self.BOOT_WALL_SECONDS,
            )
        except (AllTiersExhausted, TimeoutError) as exc:
            # Return the deterministic plan immediately so the coordinator
            # has something to seed the scheduler with, but DO NOT write
            # it to agent_probes — caching the fallback would mean every
            # subsequent boot skips the LLM forever and the agent stays
            # on the minimal seed set. Audit-only lets the next boot or
            # the next tick retry the LLM. The agent still makes
            # progress right now: signal channels, ATS polls, and
            # whatever postings fire_query finds all keep running on
            # the deterministic plan while the LLM comes back.
            plan = self._deterministic_fallback(inputs)
            if audit is not None:
                try:
                    await audit.write(
                        event="boot_decomposition_fallback_deterministic",
                        inputs={"input_hash": key},
                        outputs={"seed_queries": len(plan.seed_queries)},
                        ref_ids={
                            "probe_kind": self.kind,
                            "input_hash": key,
                        },
                        notes=str(exc),
                    )
                except Exception as audit_exc:
                    # Audit write must not swallow the tick; the A-04
                    # writer has its own structlog mirror that records
                    # the failure.
                    import structlog

                    structlog.get_logger(
                        "agent.probes.boot_decomposition",
                    ).warning(
                        "boot_fallback_audit_failed",
                        error=str(audit_exc),
                    )
            return plan

        plan = self._merge_defaults(raw, inputs)
        # ---- phase 3: write-back in a fresh short-lived session ------
        await self._persist_plan(
            session=session,
            session_factory=session_factory,
            key=key,
            plan=plan,
            duration_ms=self._ms(started),
            model_used=None,
        )
        return plan

    async def _persist_plan(
        self,
        *,
        session: AsyncSession | None,
        session_factory: Any | None,
        key: str,
        plan: BootPlan,
        duration_ms: int,
        model_used: str | None,
    ) -> None:
        """Write the probe row through a fresh session when available."""
        if session_factory is not None:
            async with session_factory() as write_session:
                await self._write_probe(
                    write_session,
                    key=key,
                    plan=plan,
                    duration_ms=duration_ms,
                    model_used=model_used,
                )
                await write_session.commit()
            return
        assert session is not None
        await self._write_probe(
            session,
            key=key,
            plan=plan,
            duration_ms=duration_ms,
            model_used=model_used,
        )

    async def _persist_and_audit(
        self,
        *,
        session: AsyncSession | None,
        session_factory: Any | None,
        audit: AuditLog | None,
        key: str,
        plan: BootPlan,
        duration_ms: int,
        model_used: str | None,
        fallback_reason: str,
    ) -> None:
        """Fallback path write + audit row."""
        await self._persist_plan(
            session=session,
            session_factory=session_factory,
            key=key,
            plan=plan,
            duration_ms=duration_ms,
            model_used=model_used,
        )
        if audit is None:
            return
        # Audit write must never abort the fallback path. The A-16
        # FastAPI factory constructs ``AuditLog(session=None)`` without a
        # ``session_factory`` — a direct ``audit.write`` then raises
        # ``RuntimeError`` ("no bound session and no session_factory").
        # Swallow any failure so the boot fallback still returns a usable
        # plan; the structured log mirror inside ``audit.write`` keeps
        # the event observable even when the DB row is lost.
        try:
            await audit.write(
                event="boot_decomposition_fallback_deterministic",
                inputs={"input_hash": key},
                outputs={"seed_queries": len(plan.seed_queries)},
                ref_ids={"probe_kind": self.kind, "input_hash": key},
                notes=fallback_reason,
            )
        except Exception:
            # Best-effort; the structlog mirror inside ``audit.write``
            # keeps the event observable even when the DB row is lost.
            import logging

            logging.getLogger(__name__).warning(
                "boot_decomposition.audit_write_failed",
                exc_info=True,
            )

    # --------------------------------------------------------------- #
    # Internals.
    # --------------------------------------------------------------- #

    async def _lookup_cache(
        self,
        session: AsyncSession,
        key: str,
    ) -> BootPlan | None:
        """Return a cached :class:`BootPlan` if a fresh row exists."""
        cutoff = datetime.now(UTC) - timedelta(days=_CACHE_TTL_DAYS)
        stmt = (
            select(AgentProbe)
            .where(
                AgentProbe.kind == ProbeKind.BOOT_DECOMPOSITION,
                AgentProbe.input_hash == key,
                AgentProbe.ts > cutoff,
            )
            .order_by(AgentProbe.ts.desc())
            .limit(1)
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None
        return BootPlan.model_validate(row.output)

    async def _write_probe(
        self,
        session: AsyncSession,
        *,
        key: str,
        plan: BootPlan,
        duration_ms: int,
        model_used: str | None,
    ) -> None:
        """Insert an :class:`AgentProbe` row with ``plan`` as the output."""
        row = AgentProbe(
            uuid=uuid4(),
            kind=ProbeKind.BOOT_DECOMPOSITION,
            input_hash=key,
            output=plan.model_dump(mode="json"),
            token_cost=0,
            duration_ms=duration_ms,
            model_used=model_used,
            ts=datetime.now(UTC),
        )
        session.add(row)
        await session.flush()

    def _render_prompt(self, inputs: BootInputs) -> str:
        """Load prompt file and splice ``inputs`` into the payload slot.

        The prompt file is reloaded on every call (ADR-001) so edits via
        the /settings endpoint take effect without a restart.
        """
        template = _prompt_path().read_text(encoding="utf-8")
        payload = json.dumps(
            inputs.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        return template.replace("{{ inputs_json }}", payload)

    def _merge_defaults(
        self,
        raw: BootPlan,
        inputs: BootInputs,
    ) -> BootPlan:
        """Backfill missing buckets deterministically from config + profile."""
        seed_queries = self._merge_seed_queries(raw.seed_queries, inputs)
        signals = self._merge_signal_channels(raw.signal_channels)
        rules = self._merge_expansion_rules(raw.expansion_rules)
        negatives = self._merge_negative_filters(raw.negative_filters, inputs)
        return BootPlan(
            seed_companies=raw.seed_companies,
            seed_queries=seed_queries,
            signal_channels=signals,
            expansion_rules=rules,
            negative_filters=negatives,
        )

    def _merge_seed_queries(
        self,
        llm: list[SeedQuery],
        inputs: BootInputs,
    ) -> list[SeedQuery]:
        """Union ``llm`` with every keyword from every tier ladder."""
        ladders = _extract_ladder_keywords(inputs.search_queries)
        seen = {(q.text.lower(), q.channel.lower()) for q in llm}
        merged = list(llm)
        for keyword in ladders:
            fp = (keyword.lower(), _SEED_QUERY_CHANNEL)
            if fp in seen:
                continue
            merged.append(
                SeedQuery(
                    text=keyword,
                    channel=_SEED_QUERY_CHANNEL,
                    intent="primary target",
                ),
            )
            seen.add(fp)
        return merged

    @staticmethod
    def _merge_signal_channels(
        llm: list[SignalChannelSpec],
    ) -> list[SignalChannelSpec]:
        """Keep supported kinds only and guarantee every built-in is present."""
        merged = [c for c in llm if c.kind in _SUPPORTED_SIGNAL_KINDS]
        have = {c.kind for c in merged}
        for default in _DEFAULT_SIGNAL_CHANNELS:
            if default.kind not in have:
                merged.append(default)
                have.add(default.kind)
        return merged

    @staticmethod
    def _merge_expansion_rules(
        llm: list[ExpansionRule],
    ) -> list[ExpansionRule]:
        """Guarantee the two §2 default rules are present."""
        triggers = {r.trigger.lower() for r in llm}
        merged = list(llm)
        for default in _DEFAULT_EXPANSION_RULES:
            # A looser membership check: substring match against the two
            # canonical phrases keeps the rule dedup tolerant of LLM
            # rewordings without duplicating the blueprint defaults.
            canonical = default.trigger.lower()
            fingerprint = _rule_fingerprint(canonical)
            if any(fingerprint in _rule_fingerprint(existing) for existing in triggers):
                continue
            merged.append(default)
        return merged

    @staticmethod
    def _merge_negative_filters(
        llm: list[NegativeFilter],
        inputs: BootInputs,
    ) -> list[NegativeFilter]:
        """Ensure ``title_blacklist`` covers dealbreakers + blacklisted stacks."""
        dealbreakers = _profile_dealbreakers(inputs.profile)
        blacklisted = _profile_blacklisted_stacks(inputs.profile)
        required = [
            *dealbreakers,
            *blacklisted,
        ]
        merged = [nf.model_copy(deep=True) for nf in llm]
        existing = next(
            (nf for nf in merged if nf.kind == "title_blacklist"),
            None,
        )
        if existing is None:
            merged.append(
                NegativeFilter(kind="title_blacklist", patterns=required),
            )
            return merged
        have = {p.lower() for p in existing.patterns}
        for pattern in required:
            if pattern.lower() not in have:
                existing.patterns.append(pattern)
                have.add(pattern.lower())
        return merged

    def _deterministic_fallback(self, inputs: BootInputs) -> BootPlan:
        """Build a no-LLM plan from profile + search_queries alone."""
        seed_queries: list[SeedQuery] = [
            SeedQuery(
                text=keyword,
                channel=_SEED_QUERY_CHANNEL,
                intent="primary target",
            )
            for keyword in _extract_ladder_keywords(inputs.search_queries)
        ]
        # Also emit profile.target_roles as seed queries so the
        # fallback is useful even if search_queries.toml is empty.
        for role in _profile_target_roles(inputs.profile):
            if any(q.text.lower() == role.lower() for q in seed_queries):
                continue
            seed_queries.append(
                SeedQuery(
                    text=role,
                    channel=_SEED_QUERY_CHANNEL,
                    intent="primary target",
                ),
            )

        dealbreakers = _profile_dealbreakers(inputs.profile)
        blacklisted = _profile_blacklisted_stacks(inputs.profile)
        negative_filters = [
            NegativeFilter(
                kind="title_blacklist",
                patterns=[*dealbreakers, *blacklisted],
            ),
        ]
        return BootPlan(
            seed_companies=[],  # profile-only fallback → no confident seeds
            seed_queries=seed_queries,
            signal_channels=list(_DEFAULT_SIGNAL_CHANNELS),
            expansion_rules=list(_DEFAULT_EXPANSION_RULES),
            negative_filters=negative_filters,
        )

    @staticmethod
    def _ms(started: float) -> int:
        """Elapsed wall time in integer ms since ``started``."""
        return int((time.perf_counter() - started) * 1000)


# --------------------------------------------------------------------------- #
# Pure helpers — pulled out so the merge rules are unit-testable in isolation.
# --------------------------------------------------------------------------- #


def _extract_ladder_keywords(search_queries: dict[str, Any]) -> list[str]:
    """Return every keyword from every tier ladder in deterministic order.

    Handles two shapes of ``search_queries.toml``: the dict-of-dicts
    layout produced by ``tomllib.load`` (``{"ladders": {tier1: {...}}}``)
    and the pre-flattened layout some tests use.
    """
    ladders = search_queries.get("ladders") or {}
    out: list[str] = []
    seen: set[str] = set()
    for tier in _LADDER_KEYS:
        block = ladders.get(tier) or {}
        keywords = block.get("keywords") or []
        for kw in keywords:
            if not isinstance(kw, str):
                continue
            low = kw.lower()
            if low in seen:
                continue
            out.append(kw)
            seen.add(low)
    return out


def _profile_target_roles(profile: dict[str, Any]) -> list[str]:
    """Pull ``candidateProfile.target_roles`` list from the profile dict."""
    block = profile.get("candidateProfile") or {}
    roles = block.get("target_roles") or []
    return [r for r in roles if isinstance(r, str)]


def _profile_dealbreakers(profile: dict[str, Any]) -> list[str]:
    """Merge every dealbreaker-class signal in the profile into one list.

    Pulls from ``filters.exclude_roles`` + ``preferences.reject_phrases``
    + ``constraints.reject_phrases`` + ``hard_no`` flag names flipped on.
    """
    out: list[str] = []
    seen: set[str] = set()

    def _extend(xs: Any) -> None:
        if not isinstance(xs, list):
            return
        for item in xs:
            if not isinstance(item, str):
                continue
            low = item.lower()
            if low in seen:
                continue
            out.append(item)
            seen.add(low)

    filters = cast("dict[str, Any]", profile.get("filters") or {})
    preferences = cast("dict[str, Any]", profile.get("preferences") or {})
    constraints = cast("dict[str, Any]", profile.get("constraints") or {})
    _extend(filters.get("exclude_roles"))
    _extend(preferences.get("reject_phrases"))
    _extend(constraints.get("reject_phrases"))

    hard_no = cast("dict[str, Any]", profile.get("hard_no") or {})
    for flag_name, enabled in hard_no.items():
        if enabled and isinstance(flag_name, str) and flag_name.lower() not in seen:
            out.append(flag_name)
            seen.add(flag_name.lower())
    return out


def _profile_blacklisted_stacks(profile: dict[str, Any]) -> list[str]:
    """Return the names of stacks the profile marks as primary-language no-go."""
    avoid_stack = cast("dict[str, Any]", profile.get("avoid_stack") or {})
    out: list[str] = []
    seen: set[str] = set()
    for stack_name, reason in avoid_stack.items():
        if not isinstance(stack_name, str):
            continue
        low = stack_name.lower()
        if low in seen:
            continue
        # Keep the label; the reason shows up in the scoring prompt only.
        _ = reason
        out.append(stack_name)
        seen.add(low)
    return out


def _rule_fingerprint(text: str) -> str:
    """Collapse whitespace + symbols so rule dedup is tolerant of rewording."""
    keep = [c for c in text.lower() if c.isalnum() or c == " "]
    return " ".join("".join(keep).split())


__all__ = ("BootDecompositionProbe",)
