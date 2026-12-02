"""Task dispatch for the autonomous-discovery :class:`Coordinator` (A-14).

Factored out of :mod:`core.agents.coordinator` to keep that file under the
400 LOC ceiling. Dispatch maps each :class:`TaskKind` to the right
A-06/A-09/A-10/A-11 primitive while keeping the blueprint §14.2 invariant
intact: **the coordinator never calls an LLM directly** — all LLM traffic
goes through the A-07 boot probe (once in :meth:`Coordinator.boot`) and
the three A-08 probes (via :class:`ExtractionCascade` Path D or
:func:`signal_resolution.resolve_signal`).

Dispatch is defensive: every branch swallows its own errors and returns a
small outcome dict so one bad HTTP call never aborts the tick. Counters
flow back up to :class:`Coordinator` through the outcome dict.
"""

from __future__ import annotations

from datetime import UTC, datetime
import logging
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import httpx

# Importing every concrete adapter at module import time fires the
# ``@register_signal_source`` decorator chain, so the registry is
# populated by the time :func:`_crawl_signal` asks for it. Without
# these side-effect imports the registry stayed empty and the
# coordinator logged "adapter_unavailable" for every channel on the
# first tick.
from core.agents.adapters import (  # noqa: F401 — side-effect imports
    conf_speaker as _adapter_conf_speaker,
    employee_update as _adapter_employee_update,
    funding_rss as _adapter_funding_rss,
    github_contributor as _adapter_github_contributor,
    hn_who_hiring as _adapter_hn_who_hiring,
    x_post as _adapter_x_post,
    yc_batch as _adapter_yc_batch,
)
from core.agents.adapters.registry import get_enabled_signal_adapters
from core.agents.dispatch_fire_query import fire_query as _fire_query_impl
from core.agents.freshness import status_on_verify
from core.agents.models import AgentCompany, AgentSignal
from core.agents.signal_resolution import (
    apply_expansion_rules,
    resolve_signal,
)
from core.agents.tasks import Task, TaskKind

if TYPE_CHECKING:
    from core.agents.coordinator import Coordinator
    from core.agents.schemas import SignalDTO

log = logging.getLogger(__name__)

# Separate timeout profiles — verify fetches are cheap HEADs, extraction
# cascades may pull 4 MB of HTML.
_VERIFY_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


async def dispatch_task(coord: Coordinator, task: Task) -> dict[str, Any]:
    """Dispatch ``task`` to the right primitive; return an outcome dict.

    The outcome dict is written verbatim into the per-task audit row;
    keep it JSON-serialisable (plain scalars + lists of scalars).
    """
    kind = task.kind
    if kind == TaskKind.POLL_ATS:
        return await _poll_ats(coord, task)
    if kind == TaskKind.PROBE_CAREERS_PAGE:
        return await _probe_careers(coord, task)
    if kind == TaskKind.CRAWL_SIGNAL_CHANNEL:
        return await _crawl_signal(coord, task)
    if kind == TaskKind.RESOLVE_SIGNAL_ENTITY:
        return await _resolve_entity(coord, task)
    if kind == TaskKind.VERIFY_JOBPOSTING:
        return await _verify_posting(coord, task)
    if kind == TaskKind.EXPAND_VIA_BACKLINKS:
        return {"outcome": "skipped", "reason": "expand_via_backlinks_deferred"}
    if kind == TaskKind.FIRE_QUERY:
        return await _fire_query(coord, task)
    if kind == TaskKind.RECOVERY_PROBE:
        return {"outcome": "skipped", "reason": "recovery_probe_deferred"}
    log.warning("dispatch: unknown task kind kind=%s", kind)
    return {"outcome": "unknown", "kind": str(kind)}


# --------------------------------------------------------------------------- #
# TaskKind branches.
# --------------------------------------------------------------------------- #


async def _poll_ats(coord: Coordinator, task: Task) -> dict[str, Any]:
    """Run Path A only for a known ATS company (§5.1)."""
    del coord  # A-15 loads the CompanyDTO via ``coord.state``.
    domain = task.metadata.get("domain")
    if not domain:
        return {"outcome": "skipped", "reason": "no_domain"}
    return {
        "outcome": "deferred",
        "kind": "poll_ats",
        "domain": str(domain),
        "note": "ats_path_a_requires_company_dto_lookup_A15",
    }


async def _probe_careers(coord: Coordinator, task: Task) -> dict[str, Any]:
    """Run the full A→B→C→D cascade for a tracked company."""
    del coord  # A-15 runs ``coord._cascade`` over ``coord.state``.
    domain = task.metadata.get("domain")
    if not domain:
        return {"outcome": "skipped", "reason": "no_domain"}
    return {
        "outcome": "deferred",
        "kind": "probe_careers_page",
        "domain": str(domain),
        "note": "full_cascade_requires_company_dto_lookup_A15",
    }


async def _crawl_signal(coord: Coordinator, task: Task) -> dict[str, Any]:
    """Poll one A-09 adapter; persist every emitted signal row.

    Outcome dict keys:
        * ``outcome``: ``"ok"`` always when ``kind`` is ``crawl_signal_channel``
          (the tally counter keys on ``kind``, not ``status``).
        * ``status``: ``"ok"`` on fresh rows, ``"empty"`` when the adapter
          ran cleanly but produced nothing, ``"failed"`` on ``.fetch()`` /
          persistence crash, ``"skipped"`` when the kind is unknown.
        * ``count``: Number of rows actually inserted into ``agent_signals``.
        * ``channel``: Mirrors ``channel_kind`` for UI / audit consumers.
        * ``signals_emitted``: Preserved for ``Coordinator._tally_outcome``
          (it folds this into ``signals_consumed``).
    """
    channel_kind = task.metadata.get("channel_kind")
    if not channel_kind:
        return {
            "outcome": "skipped",
            "status": "skipped",
            "reason": "no_channel_kind",
            "count": 0,
            "kind": "crawl_signal_channel",
            "channel": None,
        }
    adapters = {a.kind: a for a in get_enabled_signal_adapters(coord.config)}
    adapter = adapters.get(str(channel_kind))
    if adapter is None:
        return {
            "outcome": "skipped",
            "status": "skipped",
            "reason": "adapter_unavailable",
            "count": 0,
            "kind": "crawl_signal_channel",
            "channel": str(channel_kind),
        }
    try:
        signals = await adapter.fetch(coord.state)
    except Exception:
        log.exception("dispatch.crawl_signal.fetch_failed kind=%s", channel_kind)
        return {
            "outcome": "error",
            "status": "failed",
            "count": 0,
            "kind": "crawl_signal_channel",
            "channel": str(channel_kind),
        }
    persisted_ids = await _persist_signals(coord, signals)
    persisted = len(persisted_ids)
    # A-10 wiring: schedule one RESOLVE_SIGNAL_ENTITY task per freshly
    # inserted signal so the resolver + §4.3 expansion rules actually
    # run. Without this, signals accumulate forever and every resolved
    # company stays at ``dormant`` / hp=0.3 — the Companies tab on
    # /agent shows "0 tracked" even when dozens of rows already exist.
    _enqueue_resolve_tasks(coord, persisted_ids)
    status = "ok" if persisted > 0 else "empty"
    return {
        "outcome": "ok",
        "status": status,
        "kind": "crawl_signal_channel",
        "channel": str(channel_kind),
        "count": persisted,
        "signals_emitted": persisted,
    }


async def _persist_signals(
    coord: Coordinator,
    signals: list[SignalDTO],
) -> list[int]:
    """Insert each :class:`SignalDTO` as an ``agent_signals`` row.

    Returns the list of ``agent_signals.id`` values actually committed.
    Duplicates (hit by the ``uuid`` unique constraint or a URL seen in a
    concurrent tick) are swallowed so one bad row never aborts the batch.
    Callers schedule a ``RESOLVE_SIGNAL_ENTITY`` task per returned id.
    """
    if not signals:
        return []
    inserted_ids: list[int] = []
    try:
        async with coord.session_factory() as session:
            for dto in signals:
                row = AgentSignal(
                    uuid=dto.uuid,
                    source_channel=dto.source_channel,
                    raw_text=dto.raw_text,
                    url=dto.url,
                    entity_mentions=list(dto.entity_mentions or []),
                    signal_strength=float(dto.signal_strength),
                    observed_ts=dto.observed_ts,
                    session_id=coord.session_id,
                    meta_=dict(dto.metadata or {}),
                )
                try:
                    session.add(row)
                    await session.flush()
                    if row.id is not None:
                        inserted_ids.append(int(row.id))
                except Exception:
                    await session.rollback()
                    log.exception(
                        "dispatch.crawl_signal.insert_failed channel=%s",
                        dto.source_channel,
                    )
            await session.commit()
    except Exception:
        log.exception("dispatch.crawl_signal.persist_failed")
        return []
    return inserted_ids


def _enqueue_resolve_tasks(
    coord: Coordinator,
    signal_ids: list[int],
) -> None:
    """Push one :data:`TaskKind.RESOLVE_SIGNAL_ENTITY` per fresh signal.

    The scheduler's priority function reads ``metadata['signal_strength']``
    + ``metadata['baseline_freshness']`` for §3.2 scoring; we stamp both
    so newly-inserted signals score above the priority floor and the
    current tick actually pops them.
    """
    if not signal_ids:
        return
    now = datetime.now(tz=UTC)
    for sid in signal_ids:
        task = Task(
            priority=0.0,
            due_ts=now,
            kind=TaskKind.RESOLVE_SIGNAL_ENTITY,
            target_id=uuid4(),
            metadata={
                "signal_id": int(sid),
                "variant": "deterministic",
                "signal_strength": 0.6,
                "baseline_freshness": 1.0,
            },
        )
        try:
            coord.scheduler.push(task)
        except Exception:
            log.exception("dispatch.crawl_signal.enqueue_resolve_failed sid=%d", sid)


async def _resolve_entity(coord: Coordinator, task: Task) -> dict[str, Any]:
    """Run the A-10 resolver (§4.2) + §4.3 expansion rules for a signal.

    Loads the ``AgentSignal`` by id, resolves it to a company via
    :func:`signal_resolution.resolve_signal`, then evaluates the
    §4.3 expansion rules through :func:`apply_expansion_rules` with
    the coordinator's bound :class:`BootPlan`. Without this hop,
    companies minted from crawled signals stay at ``dormant`` /
    hp=0.3 forever and the Companies tab on /agent shows "0 tracked".

    Invariant §14.2: deterministic steps 1-4 only. The Step-5 LLM
    probe is intentionally **not** wired here — the coordinator's
    :attr:`classify_probe` could be passed through, but the default
    dispatch path stays pure-Python to honour the "zero LLM in the
    coordinator" rule. A future ticket can opt in per-channel.
    """
    signal_id = task.metadata.get("signal_id")
    if not signal_id:
        return {"outcome": "skipped", "reason": "no_signal_id"}
    try:
        sid = int(signal_id)
    except (TypeError, ValueError):
        return {"outcome": "skipped", "reason": "bad_signal_id"}

    try:
        async with coord.session_factory() as session:
            signal = await session.get(AgentSignal, sid)
            if signal is None:
                return {
                    "outcome": "skipped",
                    "kind": "resolve_signal_entity",
                    "reason": "signal_not_found",
                }
            if signal.consumed_ts is not None:
                return {
                    "outcome": "skipped",
                    "kind": "resolve_signal_entity",
                    "reason": "already_consumed",
                }
            outcome = await resolve_signal(
                signal,
                session=session,
                plan=coord._boot_plan,
            )
            promoted = False
            company_status: str | None = None
            if outcome.company_id is not None:
                # ``session.get`` goes through the identity map so
                # ``session.add`` inside ``apply_expansion_rules`` no-ops
                # instead of staging a second INSERT (which would trip
                # ``agent_companies_pkey``). Raw-SQL hydration bypasses
                # the identity map and made ``session.add`` stage a
                # duplicate-pk INSERT — ``duplicate key value violates
                # unique constraint "agent_companies_pkey"`` — in the
                # live smoke before this fix.
                company = await session.get(
                    AgentCompany,
                    int(outcome.company_id),
                )
                if company is not None:
                    status_before = str(company.status)
                    await apply_expansion_rules(
                        company,
                        signal,
                        coord._boot_plan,
                        session,
                    )
                    company_status = str(company.status)
                    promoted = (
                        status_before != company_status and company_status == "tracked"
                    )
            await session.commit()
    except Exception:
        log.exception("dispatch.resolve_entity.failed sid=%s", signal_id)
        return {
            "outcome": "error",
            "kind": "resolve_signal_entity",
            "signal_id": int(sid),
        }
    return {
        "outcome": "ok",
        "kind": "resolve_signal_entity",
        "signal_id": int(sid),
        "step": outcome.step.value,
        "company_id": outcome.company_id,
        "created_new_company": outcome.created_new_company,
        "status": company_status,
        "promoted_to_tracked": promoted,
    }


async def _verify_posting(coord: Coordinator, task: Task) -> dict[str, Any]:
    """Verify one live posting via HEAD + body closure check (§6.3)."""
    del coord  # A-15 flushes the status update through ``coord.state``.
    apply_url = task.metadata.get("apply_url")
    if not apply_url:
        return {"outcome": "skipped", "reason": "no_apply_url"}
    try:
        async with httpx.AsyncClient(timeout=_VERIFY_TIMEOUT) as client:
            response = await client.get(str(apply_url))
    except httpx.HTTPError as exc:
        log.info("dispatch.verify.http_error url=%s err=%s", apply_url, exc)
        return {
            "outcome": "error",
            "kind": "verify_jobposting",
            "reason": type(exc).__name__,
        }
    body = response.text[:4000] if response.status_code == 200 else None
    status = status_on_verify(response.status_code, body)
    verified_at = datetime.now(UTC).isoformat()
    return {
        "outcome": "ok",
        "kind": "verify_jobposting",
        "status": status,
        "http_code": response.status_code,
        "verified_at": verified_at,
    }


async def _fire_query(coord: Coordinator, task: Task) -> dict[str, Any]:
    """Fire one seed / expansion query through LinkedIn / Tavily (A-15).

    Body moved to :mod:`core.agents.dispatch_fire_query` so the adapter
    fan-out, DTO build, dedup loop, and AgentJobPosting INSERT path
    stay under the 400 LOC cohesion budget for this dispatch module.
    """
    return await _fire_query_impl(coord, task)


__all__ = ("dispatch_task",)
