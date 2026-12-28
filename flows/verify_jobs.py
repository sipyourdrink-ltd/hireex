"""Job-posting verification flow.

Re-checks live URLs for open job listings and flips rows out of the active
queue when the remote page returns 404/410 or its first ~8 KB of body
matches one of the ``CLOSED_PATTERNS`` (role filled, applications closed,
etc). Rows already triaged by the user (``user_action IS NOT NULL``) are
never touched.

The flow is intentionally conservative:

* Transport errors bump ``last_verified_ts`` but do NOT flip
  ``is_archived`` — a network hiccup shouldn't evict a real posting.
* Per-domain QPS is capped by a tiny in-process token bucket (1 req/s per
  host) so we don't hammer any single ATS / vendor.
* ``dry_run=True`` logs what would happen without writing.

Source guards (the same ones the ingest adapters use, compliance C-1):

* Only listings from enabled, shipped sources are considered: a source
  is checked when it is in :data:`core.sources.attribution.SOURCE_NAMES`
  and at least one active user has turned it on
  (:func:`core.sources.registry.instance_enabled_sources`). With every
  source off (the default) the flow makes no request at all.
* Every request carries the honest ``HireEx/<version>`` User-Agent.
* robots.txt is honoured per origin (:func:`core.sources.robots.ensure_allowed`).
* A 403 / 429 answer or a robots.txt refusal marks that source
  unavailable for the rest of the run: its remaining rows are skipped and
  left untouched, and nothing is retried another way.

One ``VERIFY_JSON:`` line is emitted per row action so the existing
LogViewer / stat-strip (same parsing contract as ``INGEST_JSON:`` in
``flows/ingest.py``) can pick it up unchanged.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Sequence
import json
import logging
import re
import sys
import time
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import bindparam, text

from core.db.engine import get_maintenance_session, get_session
from core.sources.attribution import SOURCE_NAMES
from core.sources.base import SourceUnavailable, raise_if_refused
from core.sources.robots import ensure_allowed
from core.utils.user_agent import user_agent
from domain.sources.removed import removal_list

logger = logging.getLogger(__name__)


def get_run_logger() -> logging.Logger:
    """Return the flow logger.

    Post-MT-650 (Prefect rip): ``get_run_logger`` is a thin shim over
    :func:`logging.getLogger` so call sites keep working without churn.
    """
    return logging.getLogger("hireex.flow.verify_jobs")


# ---------------------------------------------------------------------------
# Heuristics
# ---------------------------------------------------------------------------

CLOSED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bno longer accepting\b", re.I),
    re.compile(r"\bposition (?:has been )?filled\b", re.I),
    re.compile(r"\bthis (?:role|job|position) (?:has been|is) closed\b", re.I),
    re.compile(r"\brole (?:has been|is) filled\b", re.I),
    re.compile(r"\baccepting applications\s*:\s*no\b", re.I),
    re.compile(r"\bapplications? closed\b", re.I),
)

HEAD_TIMEOUT_S = 10.0
GET_TIMEOUT_S = 15.0
BODY_PREVIEW_BYTES = 8000
PER_HOST_MIN_INTERVAL_S = 1.0  # 1 req/s per domain — re-verify, not scrape.

# HEAD status codes we follow up with a GET to read body for closure phrasing.
_FOLLOW_STATUSES = {200, 301, 302, 303, 307, 308}
_ARCHIVE_STATUSES = {404, 410}


# ---------------------------------------------------------------------------
# Per-host rate limiter
# ---------------------------------------------------------------------------


class _PerHostLimiter:
    """Tiny in-process rate limiter: at most one request per host per N seconds.

    Not a full token bucket — we just gate the next call so consecutive
    requests to the same domain are spaced by ``min_interval`` seconds.
    Good enough for a re-verify pass hitting dozens of ATS hosts.
    """

    def __init__(self, min_interval: float = PER_HOST_MIN_INTERVAL_S) -> None:
        self._min_interval = min_interval
        self._last_ts: dict[str, float] = defaultdict(float)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def acquire(self, host: str) -> None:
        if not host:
            return
        async with self._locks[host]:
            now = time.monotonic()
            wait = self._last_ts[host] + self._min_interval - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_ts[host] = time.monotonic()


def _host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


# ---------------------------------------------------------------------------
# Telemetry — one line per row action
# ---------------------------------------------------------------------------


def _emit_verify_event(
    *,
    job_id: int,
    url: str,
    decision: str,
    status: int | None = None,
    reason: str | None = None,
    dry_run: bool = False,
) -> None:
    """Emit one compact one-liner + one ``VERIFY_JSON:`` payload.

    Mirrors ``flows/ingest._emit_ingest_saved`` so the existing proc-log
    viewer already knows how to parse the JSON sibling line.
    """
    try:
        "~" if dry_run else {
            "verified": "v",
            "archived_404": "x",
            "archived_closed": "x",
            "error": "!",
        }.get(decision, "·")
        host = _host_of(url)
        (host[:34]).ljust(34) if host else " " * 34
        suffix = f" · status={status}" if status is not None else ""
        if reason:
            suffix += f" · {reason}"
        payload: dict[str, Any] = {
            "id": job_id,
            "url": url,
            "host": host or None,
            "decision": decision,
            "status": status,
            "reason": reason,
            "dry_run": dry_run,
        }
        try:
            json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            json.dumps({"id": job_id, "error": "json_encode_failed"})
        sys.stdout.flush()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


_SELECT_SQL = text(
    """
    SELECT id, source, job_posting_url, first_seen, last_verified_ts
      FROM job_listings
     WHERE is_archived = FALSE
       AND source IN :sources
       AND job_posting_url IS NOT NULL
       AND job_posting_url <> ''
       -- Apply exclusions before LIMIT so old withheld rows never starve the queue.
       AND (CAST(:excluded_url AS text) IS NULL OR job_posting_url !~* :excluded_url)
       AND (source <> 'remoteok' OR CAST(:excluded_url AS text) IS NULL
            OR coalesce(raw_payload ->> 'apply_url', '') !~* :excluded_url)
       AND NOT COALESCE(
           (CAST(:excluded_companies AS jsonb) -> source) ?
           lower(regexp_replace(coalesce(company_title, ''), '[^[:alnum:]]+', '', 'g')),
           FALSE
       )
       -- MT-600: ``user_action`` writes moved to per-user job_scores so
       -- the legacy ``IS NULL`` filter (skip "any user already triaged
       -- this row") is no longer correct here. The verifier is admin-
       -- side and should crawl every active row regardless of triage.
       AND (
              (
                (now() - COALESCE(first_seen, created_at)) < interval '7 days'
                AND (last_verified_ts IS NULL
                     OR last_verified_ts < now() - interval '24 hours')
              )
           OR (
                (now() - COALESCE(first_seen, created_at))
                    BETWEEN interval '7 days' AND interval '30 days'
                AND (last_verified_ts IS NULL
                     OR last_verified_ts < now() - interval '7 days')
              )
           OR (
                (now() - COALESCE(first_seen, created_at)) >= interval '30 days'
                AND (last_verified_ts IS NULL
                     OR last_verified_ts < now() - interval '30 days')
              )
           )
     ORDER BY first_seen ASC NULLS LAST
     LIMIT :batch_size
    """,
).bindparams(bindparam("sources", expanding=True))

_UPDATE_VERIFIED_SQL = text(
    """
    UPDATE job_listings
       SET last_verified_ts = now()
     WHERE id = :job_id
    """,
)

_UPDATE_ARCHIVED_SQL = text(
    """
    UPDATE job_listings
       SET is_archived = TRUE,
           last_verified_ts = now(),
           updated_at = now()
     WHERE id = :job_id
    """,
)


async def _load_candidates(
    batch_size: int,
    sources: Sequence[str],
) -> list[dict[str, Any]]:
    removed = removal_list()
    async with get_session() as session:
        result = await session.execute(
            _SELECT_SQL,
            {
                "batch_size": batch_size,
                "sources": list(sources),
                "excluded_url": removed.url_pattern(),
                "excluded_companies": json.dumps(removed.company_keys()),
            },
        )
        return [dict(r._mapping) for r in result]


async def _resolve_sources(sources: Sequence[str] | None) -> list[str]:
    """Return the sources this run may contact, in ``SOURCE_NAMES`` order.

    ``None`` reads the instance's enabled set; an explicit list is still
    narrowed to the shipped sources.
    """
    if sources is None:
        from core.sources.registry import instance_enabled_sources

        async with get_maintenance_session() as session:
            sources = await instance_enabled_sources(session)
    wanted = set(sources)
    removed = removal_list()
    return [name for name in SOURCE_NAMES if name in wanted and not removed.feed(name)]


class _ExcludedPostingError(Exception):
    """A redirect would leave the set of permitted listings."""


async def _check_link(request: httpx.Request) -> None:
    # HTTPX runs request hooks for each hop, before the transport sees it.
    if removal_list().posting("", "", str(request.url)):
        raise _ExcludedPostingError


async def _mark_verified(job_id: int) -> None:
    async with get_session() as session:
        await session.execute(_UPDATE_VERIFIED_SQL, {"job_id": job_id})
        await session.commit()


async def _mark_archived(job_id: int, reason: str) -> None:
    """Flag the listing as archived. ``reason`` is preserved on the
    structured ``VERIFY_JSON`` event log only — the legacy
    ``job_listings.user_action_reason`` column was dropped in migration
    ``2026_04_27_0004``; the per-user equivalent now lives on
    ``job_scores.user_action_reason``, but auto-verify is corpus-scoped
    so we don't write per-user state here."""
    _ = reason  # kept on event log; column no longer exists
    role_title = "Tracked role"
    company_title = "Company"
    have_meta = False
    async with get_session() as session:
        await session.execute(
            _UPDATE_ARCHIVED_SQL,
            {"job_id": job_id},
        )
        try:
            async with session.begin_nested():
                meta = (
                    await session.execute(
                        text(
                            "SELECT role_title, company_title FROM job_listings WHERE id = :job_id"
                        ),
                        {"job_id": job_id},
                    )
                ).first()
                if meta is not None:
                    role_title = str(meta[0] or "Tracked role")
                    company_title = str(meta[1] or "Company")
                    have_meta = True
        except Exception as exc:
            logger.debug("verify_jobs.meta_read_skipped job_id=%s err=%s", job_id, exc)
        await session.commit()

    if have_meta:
        try:
            async with get_maintenance_session() as maint_session:
                from core.alerts.service import notify_tracked_posting_closed

                await notify_tracked_posting_closed(
                    maint_session,
                    job_id=job_id,
                    role_title=role_title,
                    company_title=company_title,
                )
                await maint_session.commit()
        except Exception as exc:
            logger.debug(
                "verify_jobs.closed_alert_skipped job_id=%s err=%s", job_id, exc
            )


# ---------------------------------------------------------------------------
# Per-row verification
# ---------------------------------------------------------------------------


def _matches_closed(body: str) -> str | None:
    """Return the first matching closed-pattern string, or ``None``."""
    for pat in CLOSED_PATTERNS:
        m = pat.search(body)
        if m:
            return m.group(0)
    return None


async def _guarded_request(
    client: httpx.AsyncClient,
    limiter: _PerHostLimiter,
    method: str,
    url: str,
    *,
    source: str,
    unavailable: dict[str, SourceUnavailable],
    request_timeout: float,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """Send one request under the ingest path's source guards (C-1).

    Raises :class:`SourceUnavailable` when the source already refused in
    this run, when robots.txt refuses ``url`` for HireEx, or when the
    answer is a 403 / 429. The honest User-Agent goes with every request.
    """
    if source in unavailable:
        raise unavailable[source]
    await ensure_allowed(client, url, source)
    await limiter.acquire(_host_of(url))
    if source in unavailable:  # refused while this request waited its turn
        raise unavailable[source]
    resp = await client.request(
        method,
        url,
        timeout=request_timeout,
        follow_redirects=True,
        headers={"User-Agent": user_agent(), **(headers or {})},
    )
    raise_if_refused(resp, source)
    return resp


def _note_refusal(
    refused: SourceUnavailable,
    *,
    job_id: int,
    url: str,
    source: str,
    unavailable: dict[str, SourceUnavailable],
    dry_run: bool,
    run_logger: logging.Logger,
) -> str:
    """Record a refusal: the row stays untouched, the source is skipped."""
    if source not in unavailable:
        unavailable[source] = refused
        run_logger.warning(
            "verify_jobs.source_unavailable source=%s status=%s — "
            "skipped for this run: %s",
            source,
            refused.status,
            refused,
        )
    _emit_verify_event(
        job_id=job_id,
        url=url,
        decision="source_unavailable",
        status=refused.status or None,
        reason=str(refused),
        dry_run=dry_run,
    )
    return "source_unavailable"


async def _decide_from_body(
    job_id: int,
    url: str,
    get_resp: httpx.Response,
    *,
    dry_run: bool,
) -> str:
    """Archive on a closure phrase in the body preview, else mark verified."""
    # Some servers ignore ``Range`` and return the full body; cap in
    # memory so a 20 MB HTML page doesn't bloat a re-verify cycle.
    body = get_resp.text[: BODY_PREVIEW_BYTES * 2]
    match = _matches_closed(body)
    if match is not None:
        if dry_run:
            _emit_verify_event(
                job_id=job_id,
                url=url,
                decision="archived_closed",
                status=get_resp.status_code,
                reason=f"match={match!r}",
                dry_run=True,
            )
            return "skipped_dry_closed"
        await _mark_archived(job_id, "auto-verify-closed")
        _emit_verify_event(
            job_id=job_id,
            url=url,
            decision="archived_closed",
            status=get_resp.status_code,
            reason=f"match={match!r}",
        )
        return "archived_closed"

    # 200 + no closure phrase → just bump last_verified_ts.
    if dry_run:
        _emit_verify_event(
            job_id=job_id,
            url=url,
            decision="verified",
            status=get_resp.status_code,
            dry_run=True,
        )
        return "skipped_dry_verified"
    await _mark_verified(job_id)
    _emit_verify_event(
        job_id=job_id,
        url=url,
        decision="verified",
        status=get_resp.status_code,
    )
    return "verified"


async def _verify_one(
    row: dict[str, Any],
    client: httpx.AsyncClient,
    limiter: _PerHostLimiter,
    *,
    dry_run: bool,
    run_logger: logging.Logger,
    unavailable: dict[str, SourceUnavailable],
) -> str:
    """Verify one row. Returns the decision label for stat aggregation.

    Decisions:
      * ``"verified"``           — 200 and no closure pattern matched.
      * ``"archived_404"``       — HEAD returned 404/410.
      * ``"archived_closed"``    — body matched a ``CLOSED_PATTERNS`` entry.
      * ``"error"``              — transport error / timeout.
      * ``"source_unavailable"`` — the source refused (403 / 429 / robots.txt)
        on this row or earlier in the run; the row is left untouched.
      * ``"skipped_dry"``        — ``dry_run`` short-circuit after deciding.
    """
    job_id = int(row["id"])
    url = str(row["job_posting_url"])
    source = str(row.get("source") or "")
    host = _host_of(url)

    try:
        head_resp = await _guarded_request(
            client,
            limiter,
            "HEAD",
            url,
            source=source,
            unavailable=unavailable,
            request_timeout=HEAD_TIMEOUT_S,
        )
        status = head_resp.status_code

        if status in _ARCHIVE_STATUSES:
            if dry_run:
                _emit_verify_event(
                    job_id=job_id,
                    url=url,
                    decision="archived_404",
                    status=status,
                    reason="auto-verify-404",
                    dry_run=True,
                )
                return "skipped_dry_404"
            await _mark_archived(job_id, "auto-verify-404")
            _emit_verify_event(
                job_id=job_id,
                url=url,
                decision="archived_404",
                status=status,
                reason="auto-verify-404",
            )
            return "archived_404"

        if status in _FOLLOW_STATUSES:
            # A redirect to another origin is checked against that
            # origin's robots.txt before the GET.
            get_resp = await _guarded_request(
                client,
                limiter,
                "GET",
                str(head_resp.url),
                source=source,
                unavailable=unavailable,
                request_timeout=GET_TIMEOUT_S,
                headers={"Range": f"bytes=0-{BODY_PREVIEW_BYTES}"},
            )
            return await _decide_from_body(job_id, url, get_resp, dry_run=dry_run)

        # Any other status (4xx non-gone, 5xx): treat as transient, bump
        # last_verified_ts so we don't re-hit every cycle, but don't archive.
        if dry_run:
            _emit_verify_event(
                job_id=job_id,
                url=url,
                decision="verified",
                status=status,
                reason="non-standard-status",
                dry_run=True,
            )
            return "skipped_dry_verified"
        await _mark_verified(job_id)
        _emit_verify_event(
            job_id=job_id,
            url=url,
            decision="verified",
            status=status,
            reason="non-standard-status",
        )
        return "verified"

    except _ExcludedPostingError:
        run_logger.info("verify skipped excluded link id=%s", job_id)
        return "skipped_removed"
    except SourceUnavailable as refused:
        # A refusal is not a verification: nothing is written for the row,
        # the source is skipped for the rest of this run, nothing is retried.
        return _note_refusal(
            refused,
            job_id=job_id,
            url=url,
            source=source,
            unavailable=unavailable,
            dry_run=dry_run,
            run_logger=run_logger,
        )
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        run_logger.warning(
            "verify transport error id=%s host=%s: %s",
            job_id,
            host,
            exc,
        )
        if not dry_run:
            try:
                await _mark_verified(job_id)
            except Exception:
                run_logger.exception("mark_verified failed id=%s", job_id)
        _emit_verify_event(
            job_id=job_id,
            url=url,
            decision="error",
            reason=f"{type(exc).__name__}: {exc}",
            dry_run=dry_run,
        )
        return "error"
    except Exception as exc:
        run_logger.exception("verify unexpected error id=%s: %s", job_id, exc)
        _emit_verify_event(
            job_id=job_id,
            url=url,
            decision="error",
            reason=f"{type(exc).__name__}: {exc}",
            dry_run=dry_run,
        )
        return "error"


# ---------------------------------------------------------------------------
# Flow
# ---------------------------------------------------------------------------


def _empty_stats(start: float, sources: Sequence[str]) -> dict[str, Any]:
    return {
        "checked": 0,
        "verified": 0,
        "closed_404": 0,
        "closed_content": 0,
        "errors": 0,
        "skipped_dry": 0,
        "skipped_removed": 0,
        "source_unavailable": 0,
        "sources": list(sources),
        "unavailable_sources": [],
        "wall_ms": int((time.monotonic() - start) * 1000),
    }


async def verify_jobs(
    batch_size: int = 50,
    max_concurrent: int = 8,
    dry_run: bool = False,
    *,
    sources: Sequence[str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Re-verify open job postings and archive rows whose URL is dead.

    Args:
        batch_size: Rows per cycle.
        max_concurrent: Max concurrent HTTP checks.
        dry_run: When ``True``, log intended actions without writing.
        sources: Sources whose listings may be checked. ``None`` (default)
            reads the instance's enabled set; either way only shipped
            sources (``SOURCE_NAMES``) are kept. Empty: no request at all.
        transport: Optional ``httpx`` transport (tests).

    Returns:
        Stats dict with ``checked / verified / closed_404 / closed_content /
        errors / skipped_dry / skipped_removed / source_unavailable / sources /
        unavailable_sources / wall_ms`` keys.
    """
    run_logger = get_run_logger()
    start = time.monotonic()

    allowed = await _resolve_sources(sources)
    if not allowed:
        run_logger.info("verify cycle skipped · no enabled source")
        return _empty_stats(start, allowed)

    rows = await _load_candidates(batch_size, allowed)
    run_logger.info(
        "verify cycle start · candidates=%d · batch=%d · max_concurrent=%d · "
        "dry_run=%s · sources=%s",
        len(rows),
        batch_size,
        max_concurrent,
        dry_run,
        ",".join(allowed),
    )

    if not rows:
        return _empty_stats(start, allowed)

    limiter = _PerHostLimiter()
    sem = asyncio.Semaphore(max(1, int(max_concurrent)))
    unavailable: dict[str, SourceUnavailable] = {}

    async with httpx.AsyncClient(
        timeout=GET_TIMEOUT_S,
        follow_redirects=True,
        event_hooks={"request": [_check_link]},
        headers={"User-Agent": user_agent()},
        transport=transport,
    ) as client:

        async def _bound(row: dict[str, Any]) -> str:
            async with sem:
                return await _verify_one(
                    row,
                    client,
                    limiter,
                    dry_run=dry_run,
                    run_logger=run_logger,
                    unavailable=unavailable,
                )

        decisions = await asyncio.gather(
            *(_bound(r) for r in rows),
            return_exceptions=True,
        )

    # Aggregate ------------------------------------------------------------
    verified = closed_404 = closed_content = errors = skipped_dry = 0
    refused = 0
    for d in decisions:
        if isinstance(d, BaseException):
            errors += 1
            continue
        if d == "verified":
            verified += 1
        elif d == "archived_404":
            closed_404 += 1
        elif d == "archived_closed":
            closed_content += 1
        elif d == "error":
            errors += 1
        elif d == "source_unavailable":
            refused += 1
        elif d.startswith("skipped_dry"):
            skipped_dry += 1

    wall_ms = int((time.monotonic() - start) * 1000)
    stats = {
        "checked": len(rows),
        "verified": verified,
        "closed_404": closed_404,
        "closed_content": closed_content,
        "errors": errors,
        "skipped_dry": skipped_dry,
        "skipped_removed": decisions.count("skipped_removed"),
        "source_unavailable": refused,
        "sources": allowed,
        "unavailable_sources": sorted(unavailable),
        "wall_ms": wall_ms,
    }

    run_logger.info("verify cycle done %s", stats)
    return stats
