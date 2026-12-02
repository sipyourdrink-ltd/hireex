"""Per-user scoring upsert wrapper (MT-04, extended by MT-07).

The scoring flow used to write the score cluster (match/penalty/risk/
friction/unified + the five 0-10 axes + reasoning + tailoring_hint)
into ``job_listings.*_score`` columns. MT-04 routes those writes into
the per-(user, job) ``job_scores`` table so two users can hold two
distinct ranked lists for the same shared corpus row.

This module exposes:

* :func:`upsert_job_score` — the canonical ``INSERT … ON CONFLICT
  (user_id, job_id) DO UPDATE`` against ``job_scores``. Idempotent by
  construction.
* :func:`score_and_persist` — the MT-07 wrapper that consults
  :func:`core.scoring.reuse.find_donor` BEFORE calling the LLM. In
  shadow mode (default) both paths run and the would-have-been-copied
  delta lands in ``score_reuse_audit``. In live mode (post-MT-15 flag
  flip) eligible users with a viable donor short-circuit the LLM call
  entirely; the row is stamped with ``score_origin =
  copied_from_user_<UUID>`` and ``score_origin_similarity``.
* :func:`reuse_policy` — MT-803 follow-up to MT-802. Returns a
  :class:`ReusePolicy` per ``(plan, has_byok, is_admin)`` triple so
  the donor-reuse short-circuit decision and the shadow-recheck
  sample rate are a pure function of the user's billing posture.

Wave 1c (MT-08) extends this surface with tier-aware fan-out caps;
the ``plan`` argument on :func:`score_and_persist` is the seam.

MT-311 / MT-317 / MT-318 — :class:`ScorePayload` carries three new
optional fields the score drawer consumes: ``reasoning_summary``
(one-sentence agent voice), ``match_evidence`` (structured CV ↔ JD
pairs persisted as JSONB), and ``dealbreaker_reason`` (closed enum
explaining why the platform pre-filtered the row).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import os
import random
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import JobScore
from core.scoring.reuse import (
    DonorMatch,
    audit_health,
    find_donor,
    load_donor_score,
    record_audit,
)
from core.scoring.sanitisation import strip_html

log = logging.getLogger(__name__)

# Closed enum mirroring core.scoring.schemas.DealbreakerReason. Re-declared
# here to keep the persistence layer self-contained.
DealbreakerReason = Literal[
    "visa",
    "location",
    "comp_floor",
    "il_only",
    "other",
]

# Hard cap on free-text columns persisted into ``job_scores``. The LLM
# can emit long reasoning blocks when given an evasive job description;
# storing 50 KB rows balloons table size, slows ``SELECT *`` lookups,
# and inflates row width past the JIT compile threshold. 4 KB is wide
# enough for a paragraph plus tailoring hint and is the same ballpark
# the dashboard renders; longer blocks are truncated with an ellipsis
# marker so reviewers can see the trim happened.
_REASONING_MAX_CHARS: int = 4096
_TAILORING_HINT_MAX_CHARS: int = 1024
# MT-311 — the drawer renders one sentence; cap aggressively so the JSON
# payload stays small and the column never carries multi-paragraph blobs.
_REASONING_SUMMARY_MAX_CHARS: int = 240
# MT-318 — persistence cap on each evidence list. The drawer surfaces
# three; storing more than ten inflates row width without ever rendering.
_EVIDENCE_LIST_CAP: int = 10


def _truncate_text(value: str | None, max_chars: int) -> str | None:
    """Cap ``value`` at ``max_chars`` chars; append a marker on truncation.

    Returns ``None`` unchanged. Empty/whitespace-only values normalise to
    ``None`` so the column does not store useless zero-information rows.
    """
    if value is None:
        return None
    s = str(value)
    if not s.strip():
        return None
    if len(s) <= max_chars:
        return s
    # Reserve four chars for the ellipsis marker so the persisted text
    # never exceeds ``max_chars`` total (downstream consumers read the
    # column as bounded text).
    return s[: max_chars - 4].rstrip() + " ..."


def _coerce_evidence(
    raw: object | None,
) -> dict[str, list[str]] | None:
    """Normalise inbound match-evidence into a JSONB-safe dict.

    Accepts either a :class:`MatchEvidence` instance, a plain dict, or
    ``None``. Each list is trimmed at :data:`_EVIDENCE_LIST_CAP` and
    de-duplicated (case-insensitive) so the persisted row carries a
    canonical shape regardless of how the scorer assembled it.

    Returns ``None`` when the input is missing OR every list ends up
    empty — the drawer hides the "What we matched" block in either case.
    """
    if raw is None:
        return None
    src: dict[str, Any]
    if hasattr(raw, "model_dump"):
        src = raw.model_dump()
    elif isinstance(raw, dict):
        src = raw
    else:
        return None
    out: dict[str, list[str]] = {}
    has_signal = False
    for key in ("matched", "missing", "bonus"):
        items_raw = src.get(key) or []
        if isinstance(items_raw, str):
            items_raw = [items_raw]
        seen: set[str] = set()
        cleaned: list[str] = []
        for item in items_raw:
            txt = str(item).strip()
            if not txt:
                continue
            fold = txt.casefold()
            if fold in seen:
                continue
            seen.add(fold)
            cleaned.append(txt)
            if len(cleaned) >= _EVIDENCE_LIST_CAP:
                break
        out[key] = cleaned
        if cleaned:
            has_signal = True
    if not has_signal:
        return None
    return out


def _coerce_dealbreaker(raw: object | None) -> str | None:
    """Lower-case + map free-form input into the closed dealbreaker enum.

    Same behaviour as the validator on :class:`core.scoring.schemas.JobScore`
    but local to the persistence path — keeps the upsert wrapper safe even
    when callers pass unvalidated dicts straight from JSON.
    """
    if raw is None or raw == "":
        return None
    s = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    if not s:
        return None
    if s in {"visa", "location", "comp_floor", "il_only", "other"}:
        return s
    return "other"


class ScorePayload(BaseModel):
    """Canonical score shape persisted into ``job_scores`` per ``(user_id, job_id)``.

    Mirrors the LLM's :class:`core.scoring.schemas.JobScore` contract plus
    the unified-score derivation produced by
    :func:`core.scoring.formulas.apply_scoring_formula`. All numeric
    fields are nullable on the row so a partial result (e.g. one axis
    unparsed by the scorer) still persists rather than dropping the row.
    """

    match_score: float | None = Field(default=None, ge=0, le=100)
    penalty_score: float | None = Field(default=None, ge=0, le=100)
    risk_score: float | None = Field(default=None, ge=0, le=100)
    friction_score: float | None = Field(default=None, ge=0, le=100)
    unified_score: float | None = Field(default=None, ge=0, le=100)

    role_fit: float | None = Field(default=None, ge=0, le=10)
    stack_match: float | None = Field(default=None, ge=0, le=10)
    ai_depth: float | None = Field(default=None, ge=0, le=10)
    salary_potential: float | None = Field(default=None, ge=0, le=10)
    growth: float | None = Field(default=None, ge=0, le=10)

    ai_model_version: str | None = None
    ai_model_reasoning: str | None = None
    tailoring_hint: str | None = None

    # MT-311 — one-sentence summary keyed to the strongest match signal.
    reasoning_summary: str | None = None

    # MT-318 — structured CV ↔ JD evidence. Stored as a free-form dict
    # because the SQLAlchemy column is JSONB; the upsert wrapper enforces
    # the canonical shape via :func:`_coerce_evidence`.
    match_evidence: dict[str, Any] | None = None

    # MT-317 — closed-enum tag when the platform pre-filtered this row.
    dealbreaker_reason: DealbreakerReason | None = None

    # Staleness fix (2026-04-30): days since posting_date at scoring
    # time. Pinned by ``flows/score.py`` so the persisted unified
    # score's decay is auditable without re-deriving against
    # ``now()``. ``None`` for sources without a posting_date.
    posting_age_days_at_score: float | None = None


# Columns updated on conflict — the index is implicit (uq_job_scores_user_job).
# ``updated_at`` is bumped to NOW() so dashboards can sort by recency without
# guessing whether the LLM was re-invoked.
# MT-07: ``score_origin`` and ``score_origin_similarity`` move with every
# upsert so a re-score from the LLM after a donor copy correctly resets
# them back to ``llm`` / ``NULL``.
_UPSERT_COLUMNS: tuple[str, ...] = (
    "match_score",
    "penalty_score",
    "risk_score",
    "friction_score",
    "unified_score",
    "role_fit",
    "stack_match",
    "ai_depth",
    "salary_potential",
    "growth",
    "ai_model_version",
    "ai_model_reasoning",
    "tailoring_hint",
    "score_origin",
    "score_origin_similarity",
    # MT-124: copy the calling user's ``profile_revision`` onto every
    # upsert so the LEFT JOIN in ``flows.score._get_unscored_jobs``
    # can drop stale rows back into the scoring queue.
    "profile_revision",
    # MT-311 / MT-317 / MT-318 — score-drawer payload.
    "reasoning_summary",
    "match_evidence",
    "dealbreaker_reason",
    # Staleness fix (2026-04-30) — age snapshot at scoring time.
    "posting_age_days_at_score",
)


async def upsert_job_score(
    session: AsyncSession,
    *,
    user_id: str,
    job_id: int,
    payload: ScorePayload,
    score_origin: str = "llm",
    score_origin_similarity: float | None = None,
    profile_revision: int | None = None,
) -> None:
    """Insert-or-update a ``job_scores`` row keyed on ``(user_id, job_id)``.

    Args:
        session: Async SQLAlchemy session. The caller owns commit/rollback;
            the wrapper only issues one ``execute``.
        user_id: Email-shaped tenant identifier (MT-02 widens this to a
            UUID FK to ``users(id)``; the column is ``str`` until then).
        job_id: ``job_listings.id`` of the scored row.
        payload: Canonical score cluster. ``None`` fields are passed
            through so a partially-parsed scorer result still persists.
        score_origin: MT-07 origin tag. ``'llm'`` for fresh LLM calls
            (default), ``'copied_from_user_<UUID>'`` when the row is a
            cross-user donor copy. The legacy ``'native'`` default
            shipped by MT-01 is preserved on rows the wrapper never
            touches.
        score_origin_similarity: MT-07 cosine similarity to the donor;
            ``None`` for non-copy paths.

    Side effects:
        Issues exactly one ``INSERT … ON CONFLICT DO UPDATE`` against
        ``job_scores``. ``updated_at`` is set to ``NOW()`` on every call,
        ``created_at`` is preserved on conflict (DO UPDATE only touches
        the score columns + ``updated_at``).
    """
    payload_dump = payload.model_dump()
    # MT-126: strip HTML before truncating so a ``<script>`` tag in the
    # LLM output never lands in the row. The drawer renders these
    # columns as plain text but defense-in-depth requires the DB itself
    # to never carry executable markup — protects email digests, admin
    # views, and the cross-tenant donor copy path.
    payload_dump["ai_model_reasoning"] = _truncate_text(
        strip_html(payload_dump.get("ai_model_reasoning")),
        _REASONING_MAX_CHARS,
    )
    payload_dump["tailoring_hint"] = _truncate_text(
        strip_html(payload_dump.get("tailoring_hint")),
        _TAILORING_HINT_MAX_CHARS,
    )
    # MT-311 — same sanitisation rules apply to the one-sentence summary.
    payload_dump["reasoning_summary"] = _truncate_text(
        strip_html(payload_dump.get("reasoning_summary")),
        _REASONING_SUMMARY_MAX_CHARS,
    )
    # MT-318 — coerce evidence into the canonical {matched, missing, bonus}
    # shape and drop the column entirely when nothing to render.
    payload_dump["match_evidence"] = _coerce_evidence(
        payload_dump.get("match_evidence"),
    )
    # MT-317 — defensive lower-case + closed-enum mapping (the validator
    # on JobScore already enforces this for LLM output, but ScorePayload
    # is also constructed manually from dicts in tests / donor copies).
    payload_dump["dealbreaker_reason"] = _coerce_dealbreaker(
        payload_dump.get("dealbreaker_reason"),
    )
    values: dict[str, Any] = {
        "user_id": user_id,
        "job_id": job_id,
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
        "score_origin": score_origin,
        "score_origin_similarity": score_origin_similarity,
        # MT-124: persist the revision the caller resolved at scoring
        # time. Falls back to ``1`` to keep legacy migrations / tests
        # that don't thread the revision through working unchanged.
        "profile_revision": int(profile_revision) if profile_revision else 1,
        **payload_dump,
    }
    stmt = pg_insert(JobScore.__table__).values(**values)
    set_ = {col: getattr(stmt.excluded, col) for col in _UPSERT_COLUMNS}
    set_["updated_at"] = func.now()
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "job_id"],
        set_=set_,
    )
    await session.execute(stmt)


# ---------------------------------------------------------------------------
# MT-07: cross-user score-reuse wrapper
# ---------------------------------------------------------------------------


# MT-803 follow-up: ``HIREEX_REUSE_FORCE_DISABLE=true`` is the operator
# kill-switch. Set it to neutralise reuse for every user regardless of
# plan posture — useful when the audit signal goes off the rails or a
# data-quality regression lands in the donor pool. Boolean parser is
# intentionally narrow: only the literal strings below count as truthy
# so a stray ``HIREEX_REUSE_FORCE_DISABLE=0`` cannot accidentally turn
# the gate off.
_TRUTHY_ENV_VALUES: frozenset[str] = frozenset(
    {"true", "1", "yes", "on", "y", "t"},
)


def _force_disable_active() -> bool:
    """Return ``True`` when ``HIREEX_REUSE_FORCE_DISABLE`` is set truthy.

    Read fresh on every call (no module-level cache) so an operator
    can flip the env var via container restart without redeploying
    every dependent worker. The cost is one ``os.environ.get`` per
    score call — negligible vs the LLM round-trip the gate guards.
    """
    raw = os.environ.get("HIREEX_REUSE_FORCE_DISABLE", "").strip().lower()
    return raw in _TRUTHY_ENV_VALUES


@dataclass(frozen=True, slots=True)
class ReusePolicy:
    """Per-plan donor-reuse policy decision.

    The shape is a deliberately tiny pair so the call-sites stay one
    branch deep:

    * ``allow_reuse`` — when ``False`` the donor short-circuit MUST be
      skipped and the LLM thunk runs. Free / Plus / Pro / Pro+BYOK /
      admin have very different intents around the LLM call; this
      flag flattens them.
    * ``shadow_rate`` — float in ``[0.0, 1.0]``. When ``allow_reuse``
      is ``True`` AND a donor copy lands, the caller may re-run the
      LLM with probability ``shadow_rate`` to capture a drift-detection
      audit row. ``0.0`` means "never recheck, full cost-savings",
      ``0.05`` is the Plus tier's "5% drift sampling".

    Attributes:
        allow_reuse: Honour donor copies in live mode.
        shadow_rate: Probability of an LLM re-check for drift signal
            even when reuse is allowed; range ``[0.0, 1.0]``.
    """

    allow_reuse: bool
    shadow_rate: float


def reuse_policy(
    plan: str,
    has_byok: bool,
    is_admin: bool,
) -> ReusePolicy:
    """Resolve the donor-reuse policy for one user.

    Policy table (MT-803 follow-up to MT-802):

    +-------------------+-----------+------------+----------------------------+
    | Plan              | allow_   | shadow_    | Rationale                  |
    |                   | reuse     | rate       |                            |
    +===================+===========+============+============================+
    | free              | True      | 0.00       | Cost-savings-first; Free  |
    |                   |           |            | users always reuse when   |
    |                   |           |            | the audit gate is open.   |
    +-------------------+-----------+------------+----------------------------+
    | plus              | True      | 0.05       | Reuse, but re-check 5%    |
    |                   |           |            | of donor decisions to     |
    |                   |           |            | catch live drift.         |
    +-------------------+-----------+------------+----------------------------+
    | pro (no BYOK)     | True      | 0.00       | Pro paid for fast results;|
    |                   |           |            | trust the audit gate, no  |
    |                   |           |            | shadow tax.               |
    +-------------------+-----------+------------+----------------------------+
    | pro + BYOK        | False     | 0.00       | Pro+BYOK paid for the LLM |
    |                   |           |            | specifically; honour      |
    |                   |           |            | intent and force LLM path.|
    +-------------------+-----------+------------+----------------------------+
    | admin /           | False     | 0.00       | Admins shouldn't be       |
    | ultra_admin       |           |            | scoring; if they do, give |
    |                   |           |            | them debug visibility on  |
    |                   |           |            | the LLM path.             |
    +-------------------+-----------+------------+----------------------------+

    The ``HIREEX_REUSE_FORCE_DISABLE=true`` env override forces every
    cell to ``allow_reuse=False`` for emergency rollback without a
    deploy. The override is checked at the top of this function so
    the table above is the authoritative behaviour spec only when the
    kill-switch is unset.

    Args:
        plan: Plan slug (``free`` / ``plus`` / ``pro``). Unknown slugs
            land on the most-conservative branch (``free`` semantics
            with reuse enabled) — Free is the safe default since it
            already gets the broadest cost-savings.
        has_byok: ``True`` when the user has a non-empty
            ``user_settings.openrouter_api_key``. Pro+BYOK is the only
            cell where this matters; on every other plan the BYOK
            flag is informational only because BYOK is plan-gated to
            Pro upstream (see ``core.llm.backends.openrouter``).
        is_admin: ``True`` when ``users.is_admin`` OR
            ``users.is_ultra_admin`` is set. Admins force the LLM
            path so their debug runs always exercise the live model.

    Returns:
        :class:`ReusePolicy` describing the decision; safe to pass
        through every code path because ``shadow_rate`` is bounded
        and ``allow_reuse`` is a strict boolean.
    """
    if _force_disable_active():
        log.info("score_reuse.policy disabled_by_env")
        return ReusePolicy(allow_reuse=False, shadow_rate=0.0)

    # Admins always go through the LLM. Coordinate with the admin-skip
    # agent if a downstream policy says admins shouldn't score at all;
    # default here is to pass through to the LLM path so debug runs
    # see the live model.
    if is_admin:
        return ReusePolicy(allow_reuse=False, shadow_rate=0.0)

    plan_norm = (plan or "").strip().lower()

    # Pro + BYOK pays for their own LLM tokens and explicitly opted in
    # to using the live model. Honouring intent is a contractual
    # commitment — never short-circuit them.
    if plan_norm == "pro" and has_byok:
        return ReusePolicy(allow_reuse=False, shadow_rate=0.0)

    if plan_norm == "pro":
        return ReusePolicy(allow_reuse=True, shadow_rate=0.0)

    if plan_norm == "plus":
        # 5% drift-sampling. The caller picks one Bernoulli draw via
        # ``random.random() < shadow_rate``; over a 6,500-job backlog
        # that yields ~325 LLM re-checks vs ~6,175 reuses, with the
        # canonical spend pattern for catching a slow donor-pool drift.
        return ReusePolicy(allow_reuse=True, shadow_rate=0.05)

    # Free + any unknown slug. Free is the cost-savings-first cell:
    # always reuse when the audit gate is open, never spend on a
    # shadow recheck — they aren't paying for one.
    return ReusePolicy(allow_reuse=True, shadow_rate=0.0)


def _donor_payload(donor_score: dict[str, Any]) -> ScorePayload:
    """Build a :class:`ScorePayload` from the donor's column dict.

    Defensive copy — the dict comes straight off the cursor and the
    pydantic model coerces missing axes to ``None`` so the upsert
    keeps its usual nullable-axis semantics.

    MT-913: belt-and-braces — :func:`core.scoring.reuse.load_donor_score`
    already NULLs ``ai_model_reasoning`` / ``tailoring_hint`` /
    ``reasoning_summary`` / ``match_evidence`` at the trust boundary;
    we force them ``None`` again here so a future caller wiring a
    different donor source still cannot leak cross-tenant free text
    through the reuse path.
    """
    return ScorePayload(
        match_score=donor_score.get("match_score"),
        penalty_score=donor_score.get("penalty_score"),
        risk_score=donor_score.get("risk_score"),
        friction_score=donor_score.get("friction_score"),
        unified_score=donor_score.get("unified_score"),
        role_fit=donor_score.get("role_fit"),
        stack_match=donor_score.get("stack_match"),
        ai_depth=donor_score.get("ai_depth"),
        salary_potential=donor_score.get("salary_potential"),
        growth=donor_score.get("growth"),
        ai_model_version=donor_score.get("ai_model_version"),
        # MT-913: free-text columns blanked at the trust boundary; the
        # numeric axes + cost ledger stay authoritative.
        ai_model_reasoning=None,
        tailoring_hint=None,
        reasoning_summary=None,
        match_evidence=None,
        # ``dealbreaker_reason`` is a closed enum (``visa`` / ``location``
        # / ``comp_floor`` / ``il_only`` / ``other``) — no free text or
        # PII can hide in it, so the donor's value is safe to copy.
        dealbreaker_reason=donor_score.get("dealbreaker_reason"),
    )


async def score_and_persist(
    session: AsyncSession,
    *,
    user_id: UUID | str,
    job_id: int,
    plan: str,
    threshold: float,
    shadow: bool,
    llm_call: Callable[[], Awaitable[ScorePayload]],
    min_audit_rows: int = 0,
    max_disagreement: float | None = None,
    has_byok: bool = False,
    is_admin: bool = False,
) -> tuple[ScorePayload, str]:
    """Run the donor-aware score-and-persist flow for one ``(user, job)``.

    Behaviour matrix (post-MT-04, MT-07, MT-803-followup):

    * **Shadow mode (default)** — ``shadow=True``. Always invoke
      ``llm_call`` and persist its result with ``origin='llm'``. If a
      donor is available, also append a ``score_reuse_audit`` row so
      MT-15 has data to study. No LLM calls are skipped.
    * **Live mode + reuse-eligible + donor available** — ``shadow=False``
      AND :func:`reuse_policy` returns ``allow_reuse=True`` AND
      :func:`find_donor` returns a match AND the audit gate is open.
      Copy the donor's score columns verbatim, stamp
      ``origin='copied_from_user_<UUID>'`` plus
      ``score_origin_similarity``, skip the LLM call. Plus tier
      additionally rolls a Bernoulli draw against ``shadow_rate``
      and, on a hit, ALSO invokes the LLM in the background (the
      copied row stays canonical; the LLM result lands as a
      ``score_reuse_audit`` row for drift detection).
    * **Live mode otherwise** — Pro+BYOK / admin / no donor / audit
      gate closed → run ``llm_call`` and persist with ``origin='llm'``.

    Args:
        session: Async SQLAlchemy session; caller commits the
            transaction containing this call.
        user_id: ``users.id`` of the calling user. Stored in
            ``job_scores.user_id`` and the audit row.
        job_id: ``job_listings.id`` we are scoring.
        plan: Plan slug (``'free'`` / ``'plus'`` / ``'pro'``). Routed
            through :func:`reuse_policy`.
        threshold: Cosine-similarity floor for an acceptable donor
            (``Settings.scoring.user_sim_threshold``).
        shadow: Shadow-mode flag
            (``Settings.scoring.user_sim_shadow``). v1 default True.
        llm_call: Awaitable that produces the LLM-derived
            :class:`ScorePayload`. Runs on every shadow-mode tick and
            on the LLM-forced live path. NEVER invoked when a
            live-mode reuse path with a donor short-circuits without
            a shadow re-check; on a shadow-rate hit it ALSO runs
            (the donor copy is still authoritative).
        min_audit_rows: MT-127 safety gate — the live-mode short-
            circuit refuses to fire until ``score_reuse_audit`` has
            accumulated this many rows. ``0`` (the default for legacy
            call-sites) disables the gate.
        max_disagreement: MT-127 safety gate — when not ``None``, the
            mean absolute |Δunified| over the most-recent audit rows
            must be ``≤ max_disagreement`` for the short-circuit to
            fire. ``None`` disables the gate.
        has_byok: ``True`` when the user has a non-empty
            ``user_settings.openrouter_api_key``. Pro+BYOK forces the
            LLM path so the user's OR sub-key is exercised.
        is_admin: ``True`` when ``users.is_admin`` OR
            ``users.is_ultra_admin`` is set. Forces the LLM path so
            admin debug runs always exercise the live model.

    Returns:
        ``(payload, origin)`` tuple — the payload that landed in
        ``job_scores`` and the origin tag stamped on the row. Useful
        for the caller's structured-log line.
    """
    donor: DonorMatch | None = await find_donor(
        session,
        user_id=user_id,
        job_id=job_id,
        threshold=threshold,
    )

    # MT-803-followup: per-plan policy decision. Pre-fix this branch
    # was a hard ``plan == 'pro'`` test; the policy fn collapses Free
    # / Plus / Pro / Pro+BYOK / admin into the canonical
    # ``(allow_reuse, shadow_rate)`` pair so the call-site stays one
    # boolean deep.
    policy = reuse_policy(plan, has_byok=has_byok, is_admin=is_admin)

    # Live-mode reuse short-circuit. ``shadow=False`` is the explicit
    # opt-in; ``policy.allow_reuse`` is the per-user gate; ``donor``
    # not None means we have a usable copy. MT-127: additionally
    # require ``score_reuse_audit`` to carry enough rows AND show
    # acceptable disagreement before short-circuiting. Either gate
    # failing falls through to the LLM path silently — operators see
    # the bypass rate stay at 0% in metrics until the data clears
    # the bar.
    audit_gate_open = True
    if (
        (not shadow)
        and donor is not None
        and policy.allow_reuse
        and (min_audit_rows > 0 or max_disagreement is not None)
    ):
        rows, mean_disagreement = await audit_health(
            session,
            sample_size=max(min_audit_rows, 1) * 2,
        )
        if min_audit_rows > 0 and rows < min_audit_rows:
            audit_gate_open = False
            log.info(
                "score_reuse.gate_blocked reason=insufficient_audit rows=%d min=%d",
                rows,
                min_audit_rows,
            )
        elif (
            max_disagreement is not None
            and mean_disagreement is not None
            and mean_disagreement > max_disagreement
        ):
            audit_gate_open = False
            log.info(
                "score_reuse.gate_blocked reason=high_disagreement mean=%.3f max=%.3f",
                mean_disagreement,
                max_disagreement,
            )

    if (not shadow) and donor is not None and policy.allow_reuse and audit_gate_open:
        donor_score = await load_donor_score(
            session,
            donor_job_score_id=donor.donor_job_score_id,
        )
        if donor_score:
            payload = _donor_payload(donor_score)
            origin = f"copied_from_user_{donor.donor_user_id}"
            await upsert_job_score(
                session,
                user_id=str(user_id),
                job_id=job_id,
                payload=payload,
                score_origin=origin,
                score_origin_similarity=donor.similarity,
            )

            # MT-803-followup: Plus-tier shadow re-check sampling.
            # ``policy.shadow_rate > 0`` AND a Bernoulli hit means we
            # ALSO run the LLM and append the delta to
            # ``score_reuse_audit`` so a slow donor-pool drift surfaces.
            # The donor copy is still authoritative — the LLM result
            # never lands on the row.
            if policy.shadow_rate > 0.0 and (random.random() < policy.shadow_rate):
                try:
                    llm_payload = await llm_call()
                    copied_unified = donor_score.get("unified_score")
                    if copied_unified is not None:
                        await record_audit(
                            session,
                            user_id=user_id,
                            job_id=job_id,
                            donor=donor,
                            llm_unified=llm_payload.unified_score,
                            copied_unified=float(copied_unified),
                        )
                except Exception:
                    # Shadow-recheck is observational; never break
                    # the canonical donor copy on a side-channel
                    # failure (LLM 5xx, audit-row constraint).
                    log.exception(
                        "score_reuse.shadow_recheck_failed user_id=%s job_id=%s",
                        user_id,
                        job_id,
                    )

            return payload, origin
        # Donor row vanished between lookup and load (rare race);
        # fall through to the LLM path.

    # Shadow / fallback path: run the LLM and persist as ``'llm'``.
    payload = await llm_call()
    await upsert_job_score(
        session,
        user_id=str(user_id),
        job_id=job_id,
        payload=payload,
        score_origin="llm",
        score_origin_similarity=None,
    )

    if shadow and donor is not None:
        # Capture the would-have-been-copied delta for MT-15.
        donor_score = await load_donor_score(
            session,
            donor_job_score_id=donor.donor_job_score_id,
        )
        copied_unified = donor_score.get("unified_score")
        if copied_unified is not None:
            try:
                await record_audit(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    donor=donor,
                    llm_unified=payload.unified_score,
                    copied_unified=float(copied_unified),
                )
            except Exception:  # audit is observational, never break scoring
                log.exception(
                    "score_reuse_audit_write_failed user_id=%s job_id=%s",
                    user_id,
                    job_id,
                )

    return payload, "llm"


__all__ = (
    "GEO_BUCKETS",
    "ROLE_CATALOGUE",
    "ReusePolicy",
    "ScorePayload",
    "_resolve_user_country",
    "apply_user_rerank",
    "matches_geo_buckets",
    "passes_min_floor",
    "recency_decay",
    "reuse_policy",
    "role_pref_delta",
    "score_and_persist",
    "upsert_job_score",
)


# ---------------------------------------------------------------------------
# Batch W (MT-930 / MT-931 / MT-932 / MT-963) — deterministic user re-rank.
#
# Read path only. The functions below operate on already-scored job rows
# (the LLM unified_score is fixed); they emit a *display score* the
# /score list sorts on without ever touching the persisted column. NO
# new LLM calls — every input is already on the row or in the user's
# preferences blob.
# ---------------------------------------------------------------------------

# MT-963: role catalogue. Slugs are stable; labels are i18n'd in the web
# layer. ``aliases`` are matched case-insensitively against the job's
# ``role_title``; the first hit wins. Operators extend by editing this
# tuple — no LLM, no prompt — keeping the boost path purely deterministic.
ROLE_CATALOGUE: tuple[dict[str, Any], ...] = (
    {"slug": "fde", "label": "Forward Deployed Engineer",
     "aliases": ("forward deployed", "fde", "fwd deployed")},
    {"slug": "applied_ai", "label": "Applied AI Engineer",
     "aliases": ("applied ai", "applied scientist", "ai engineer")},
    {"slug": "ml_eng", "label": "ML Engineer",
     "aliases": ("ml engineer", "machine learning engineer", "mle")},
    {"slug": "backend", "label": "Backend Engineer",
     "aliases": ("backend", "back-end", "server engineer")},
    {"slug": "platform", "label": "Platform / SRE",
     "aliases": ("platform", "sre", "site reliability", "infrastructure")},
    {"slug": "frontend", "label": "Frontend Engineer",
     "aliases": ("frontend", "front-end", "ui engineer")},
    {"slug": "mobile", "label": "Mobile Engineer",
     "aliases": ("mobile engineer", "ios engineer", "android engineer")},
    {"slug": "data_eng", "label": "Data Engineer",
     "aliases": ("data engineer", "data platform", "analytics engineer")},
    {"slug": "devrel", "label": "Developer Relations",
     "aliases": ("devrel", "developer advocate", "developer relations")},
    {"slug": "solutions_eng", "label": "Solutions Engineer",
     "aliases": ("solutions engineer", "sales engineer", "solution architect")},
    {"slug": "founding", "label": "Founding Engineer",
     "aliases": ("founding engineer", "founding eng", "first engineer")},
)

_ROLE_SLUGS: frozenset[str] = frozenset(c["slug"] for c in ROLE_CATALOGUE)

# MT-932: closed enum of geo buckets. Anything else is silently dropped
# from the user's saved selection so a stale frontend payload cannot
# corrupt the filter.
GEO_BUCKETS: frozenset[str] = frozenset({
    "remote_abroad",
    "remote_local",
    "hybrid_local",
    "onsite_local",
})

# MT-963 — boost / penalty magnitudes (points on the 0..100 scale). Tuned
# so a "preferred" role can lift a borderline 65 into the top band, but
# never override a hard 50-pt gap between two genuinely different fits.
# ``avoid`` is intentionally smaller in absolute terms (10 vs 15): users
# rarely want a role *removed* — they want it ranked lower.
_ROLE_BOOST: float = 15.0
_ROLE_PENALTY: float = 10.0


def passes_min_floor(
    unified_score: float | None,
    floor: int | None,
) -> bool:
    """Return ``True`` when ``unified_score`` clears the user's floor.

    MT-930: rows below the floor drop out of the visible list. ``None``
    score counts as "still scoring" → keep the row visible (it sorts to
    the bottom anyway via ``NULLS LAST``).

    Args:
        unified_score: LLM-emitted score or ``None`` for unscored rows.
        floor: User's persisted ``users.min_unified_score``. ``None``
            disables the gate.

    Returns:
        ``True`` to keep the row, ``False`` to drop it.
    """
    if floor is None or unified_score is None:
        return True
    return float(unified_score) >= float(floor)


def recency_decay(
    posting_age_days: float | None,
    *,
    half_life_days: float = 7.0,
    stale_threshold_days: float = 14.0,
    stale_floor: float = 0.5,
) -> float:
    """Return a deterministic decay multiplier in ``[stale_floor, 1.0]``.

    MT-931: rows older than ``stale_threshold_days`` should rank below
    fresher ones even when the raw ``unified_score`` is marginally
    higher. The multiplier follows an exponential decay with the
    half-life expressed in days, then clamps to ``stale_floor`` so a
    perfect-signal-but-30-day-old role never vanishes — it just drops
    out of the top band.

    The shape is deliberately monotonic so the re-rank is stable: every
    extra day moves the multiplier down (until the floor). NULL age
    means "unknown posting date" → multiplier 1.0 (legacy behaviour).

    Args:
        posting_age_days: Days since the job was posted (``None`` = unknown).
        half_life_days: Days at which the multiplier halves before
            the stale-cliff kicks in. Default 7 d.
        stale_threshold_days: Cliff after which the floor applies. Default
            14 d (matches the spec's "stale jobs >14d ranked too high").
        stale_floor: Minimum multiplier; default 0.5 → 50 % cap.

    Returns:
        Multiplier in ``[stale_floor, 1.0]``.
    """
    if posting_age_days is None:
        return 1.0
    age = max(0.0, float(posting_age_days))
    if age >= stale_threshold_days:
        return stale_floor
    # Within the fresh window the decay is exponential against the
    # half-life. ``age=0`` returns 1.0; ``age=half_life`` returns 0.5;
    # past the threshold the floor clamps. The clamp keeps the curve
    # safe for callers that pass extreme half-life values.
    from math import log

    factor = 0.5 ** (age / max(half_life_days, 1e-6))
    # Smooth the boundary: at the threshold the formula already yields
    # a value below the floor for the default tuning, so the explicit
    # clamp below makes the curve continuous and the cliff behaves like
    # "everything stale gets the floor".
    log_floor = stale_floor  # alias for readability
    _ = log  # kept import-local; silences the unused-import linter on the math symbol.
    return max(log_floor, min(1.0, factor))


def _job_role_slug(role_title: str | None) -> str | None:
    """Map a job's ``role_title`` to a catalogue slug, or ``None``.

    Case-insensitive substring match against each catalogue entry's
    aliases; first hit wins (catalogue order is the priority). Empty /
    unparseable titles return ``None`` so the rerank treats them as
    "no preference applies", neither boost nor penalty.
    """
    if not role_title:
        return None
    haystack = role_title.casefold()
    for entry in ROLE_CATALOGUE:
        for alias in entry["aliases"]:
            if alias in haystack:
                return entry["slug"]
    return None


def role_pref_delta(
    role_title: str | None,
    role_preferences: dict[str, Any] | None,
) -> float:
    """Return points to add to the unified score from role preferences.

    MT-963 deterministic re-rank: ``+_ROLE_BOOST`` for a preferred
    archetype, ``-_ROLE_PENALTY`` for an avoided one, ``0`` for neutral.
    The score is clamped at the call-site so the delta cannot push a row
    out of the 0..100 band.

    Args:
        role_title: ``job_listings.role_title``.
        role_preferences: User's ``role_preferences`` blob; expected
            shape ``{"prefer": [...], "avoid": [...]}``. Anything else
            (None / wrong shape) returns 0.

    Returns:
        Delta in points; ``0.0`` when no preference fires.
    """
    if not role_preferences or not isinstance(role_preferences, dict):
        return 0.0
    slug = _job_role_slug(role_title)
    if slug is None:
        return 0.0
    prefer = role_preferences.get("prefer") or []
    avoid = role_preferences.get("avoid") or []
    if not isinstance(prefer, list) or not isinstance(avoid, list):
        # Defensive: a malformed blob (e.g. user-tampered or import-time
        # type drift) must not throw on the read path. Treat as no-op.
        return 0.0
    if slug in prefer:
        return _ROLE_BOOST
    if slug in avoid:
        return -_ROLE_PENALTY
    return 0.0


def _resolve_user_country(
    geo_preferences: dict[str, Any] | None,
    fallback: str | None,
) -> str | None:
    """Pick the user's home country from the prefs blob, then a fallback.

    The geo prefs JSONB carries an optional ``country`` string the user
    types into the chip strip ("Israel" / "DE" / etc). When absent we
    fall back to ``fallback`` — typically the candidate profile's
    location.country — so the buckets still mean something for users
    who have not explicitly entered a home country.
    """
    if isinstance(geo_preferences, dict):
        candidate = geo_preferences.get("country")
        if isinstance(candidate, str) and candidate.strip():
            return candidate
    if fallback and str(fallback).strip():
        return str(fallback)
    return None


def matches_geo_buckets(
    *,
    is_remote: bool | None,
    job_country: str | None,
    user_country: str | None,
    job_location: str | None,
    geo_preferences: dict[str, Any] | None,
) -> bool:
    """Return ``True`` when a job satisfies the user's geo bucket selection.

    MT-932: closed-enum bucket filter applied as a deterministic
    predicate. ``None`` / missing preferences ⇒ no filter (visible).
    Empty bucket list ⇒ "user explicitly cleared all" → drop everything
    so the UI can render the friendly empty state without ambiguity.

    Bucket semantics (mirrors the spec):

    * ``remote_abroad``   — remote AND job_country != user_country (or
      job_country unknown — remote-only sources usually omit it).
    * ``remote_local``    — remote AND job_country == user_country.
    * ``hybrid_local``    — non-remote AND job_country == user_country
      AND ``location`` mentions "hybrid".
    * ``onsite_local``    — non-remote AND job_country == user_country
      AND ``location`` does not mention "hybrid".

    Args:
        is_remote: ``job_listings.is_remote`` (boolean ingest-time flag).
        job_country: ISO-ish country label or ``None``.
        user_country: User's persisted country (``users.country`` /
            settings) or ``None``. ``None`` collapses every bucket to
            "any" so the filter is still meaningful.
        job_location: Free-text ``role_location`` for the hybrid keyword.
        geo_preferences: User blob; expected shape
            ``{"buckets": ["remote_abroad", ...]}``.

    Returns:
        ``True`` to keep the row visible.
    """
    if not geo_preferences or not isinstance(geo_preferences, dict):
        return True
    buckets_raw = geo_preferences.get("buckets")
    if buckets_raw is None:
        return True  # no buckets key → no filter
    if not isinstance(buckets_raw, list):
        return True
    selected = [b for b in buckets_raw if isinstance(b, str) and b in GEO_BUCKETS]
    if not selected:
        # Empty selection is meaningful: user un-checked every chip.
        return False

    is_rem = bool(is_remote) if is_remote is not None else False
    job_c = (job_country or "").strip().casefold() or None
    user_c = (user_country or "").strip().casefold() or None
    loc = (job_location or "").casefold()
    same_country = (
        job_c is not None
        and user_c is not None
        and job_c == user_c
    )
    is_hybrid = "hybrid" in loc

    for bucket in selected:
        if bucket == "remote_abroad" and is_rem and not same_country:
            return True
        if bucket == "remote_local" and is_rem and same_country:
            return True
        if bucket == "hybrid_local" and not is_rem and same_country and is_hybrid:
            return True
        if bucket == "onsite_local" and not is_rem and same_country and not is_hybrid:
            return True
    return False


def apply_user_rerank(
    rows: list[dict[str, Any]],
    *,
    min_unified_score: int | None,
    role_preferences: dict[str, Any] | None,
    geo_preferences: dict[str, Any] | None,
    user_country: str | None,
) -> list[dict[str, Any]]:
    """Filter + re-score job rows deterministically (no LLM calls).

    Applies (in order):

    1. ``min_unified_score`` floor (MT-930) — drops below-floor rows.
    2. Geo-bucket filter (MT-932) — drops rows outside selected buckets.
    3. Recency decay (MT-931) — multiplies the unified_score by an
       age-aware factor; stale jobs sink.
    4. Role-archetype delta (MT-963) — additive boost / penalty after
       the decay, clamped to ``[0, 100]``.

    Each surviving row gets a ``rerank_score`` field (the re-ranked
    display number) and an ``original_unified_score`` snapshot so the
    UI / drawer can show "raw vs adjusted" if it wants. The persisted
    ``unified_score`` is NEVER mutated here — this is a read-path
    transform.

    Args:
        rows: List of dicts emitted by the jobs query — must carry at
            least ``unified_score``, ``posting_age_days_at_score`` /
            ``posting_date``, ``role_title``, ``is_remote``,
            ``role_location``, and (optionally) ``country``.
        min_unified_score: User's ``users.min_unified_score`` (or None).
        role_preferences: User's ``users.role_preferences`` JSONB.
        geo_preferences: User's ``users.geo_preferences`` JSONB.
        user_country: User's home country (string label or ISO).

    Returns:
        New list (input is not mutated) sorted by ``rerank_score``
        DESC NULLS LAST, with ties broken by raw ``unified_score`` DESC
        and finally ``id`` DESC for determinism.
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        unified = row.get("unified_score")
        if not passes_min_floor(unified, min_unified_score):
            continue
        if not matches_geo_buckets(
            is_remote=row.get("is_remote"),
            job_country=row.get("country") or row.get("country_code"),
            user_country=user_country,
            job_location=row.get("role_location"),
            geo_preferences=geo_preferences,
        ):
            continue
        # Compute the rerank multiplicand. Prefer the persisted snapshot
        # (post-MT-931 rows carry it); fall back to derived age from
        # ``posting_date`` for legacy rows.
        age = row.get("posting_age_days_at_score")
        if age is None:
            age = _age_from_posting_date(row.get("posting_date"))
        decay = recency_decay(age)
        base = float(unified) if unified is not None else 0.0
        decayed = base * decay
        delta = role_pref_delta(row.get("role_title"), role_preferences)
        rerank = max(0.0, min(100.0, decayed + delta))
        new_row = dict(row)
        new_row["original_unified_score"] = unified
        new_row["rerank_score"] = rerank
        out.append(new_row)
    out.sort(
        key=lambda r: (
            -(r.get("rerank_score") if r.get("rerank_score") is not None else -1),
            -(float(r.get("unified_score") or 0)),
            -(r.get("id") or 0),
        ),
    )
    return out


def _age_from_posting_date(posting_date: Any) -> float | None:
    """Return days since ``posting_date`` for legacy rows; ``None`` on parse fail.

    ``posting_date`` may arrive as a tz-aware datetime, a naive datetime,
    or an ISO string (asyncpg returns the first; JSON paths the second).
    Anything unparseable folds to ``None`` so the recency decay stays at
    1.0 for rows we cannot date — fail-open keeps legacy rows visible.
    """
    if posting_date is None:
        return None
    try:
        dt = posting_date
        if isinstance(dt, str):
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        delta = datetime.now(UTC) - dt
        return max(0.0, delta.total_seconds() / 86400.0)
    except (TypeError, ValueError, AttributeError):
        return None
