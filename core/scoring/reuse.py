"""Cross-user score-reuse helpers (MT-07).

This module sits between the LLM scoring engine and the per-user
``job_scores`` upsert wrapper. It exposes:

* :func:`build_profile_text` — deterministic flattening of the typed
  :class:`core.profile.schema.CandidateProfile` into a single embedding
  source string. Order of fields is part of the contract — changing it
  invalidates every existing ``users.profile_embedding`` and requires
  a one-shot rebuild via ``scripts/recompute_user_embeddings.py``.
* :func:`embed_profile` — async wrapper around the shared fastembed
  handle from :mod:`core.semantic.embedder` (BAAI/bge-small-en-v1.5,
  384 dims). No second model is loaded.
* :func:`recompute_user_embedding` — best-effort write hook called from
  ``POST /settings/commit_profile`` so a freshly-onboarded user has an
  embedding before their first scoring run.
* :func:`find_donor` — single-statement nearest-neighbour query on the
  partial HNSW index ``idx_users_profile_embedding_hnsw``. Returns the
  donor whose ``profile_embedding`` is closest to the calling user's
  AND who has already scored the same ``job_id``, breaking ties by
  donor's most-recent ``job_scores.updated_at``.
* :func:`load_donor_score` — fetch the donor's ``JobScore`` row so the
  wrapper can copy the score columns verbatim.
* :func:`record_audit` — append a ``score_reuse_audit`` row capturing
  the LLM-vs-donor delta during shadow mode.

The Pro-only plan gate, the shadow-mode flag, and the LLM short-circuit
all live in :func:`core.scoring.per_user.score_and_persist`. This module
is plumbing only.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from core.profile import CandidateProfile

log = logging.getLogger(__name__)


# Vector dimensionality of the shared fastembed model (BAAI/bge-small).
# Kept in lock-step with the migration's ``vector(384)`` declaration so
# a future model swap touches both sites in one change.
_PROFILE_EMB_DIM: int = 384


@dataclass(frozen=True, slots=True)
class DonorMatch:
    """Single donor candidate returned by :func:`find_donor`.

    Attributes:
        donor_user_id: ``users.id`` of the chosen donor.
        similarity: Cosine similarity in ``[0, 1]`` (1 = identical).
        donor_job_score_id: PK of the donor's ``job_scores`` row to
            copy. ``load_donor_score`` resolves this into a payload.
    """

    donor_user_id: UUID
    similarity: float
    donor_job_score_id: int


# ---------------------------------------------------------------------------
# Embedding text builder + fastembed encode
# ---------------------------------------------------------------------------


def build_profile_text(profile: CandidateProfile) -> str:
    """Deterministic per-user text representation for similarity search.

    Field order is part of the public contract — changing it requires a
    full re-embed via :file:`scripts/recompute_user_embeddings.py`.

    The :class:`CandidateProfile` schema is rich; we collapse it into a
    short, stable line-per-section block. Sections that map to a list
    are joined with ``", "`` (commas) for readability; multi-value
    sections that already use richer structure (geography preferences)
    use ``" | "`` to preserve ordering. The output stays well under
    the embedder's 512-token window.

    Args:
        profile: Validated candidate profile.

    Returns:
        Stable string fed to the embedder. May contain blank values
        when the profile is partly populated; the embedding still
        works (cosine just trends lower across users with mostly-empty
        profiles, which is the desired behaviour).
    """
    cp = profile.candidateProfile
    target_role = (cp.target_roles[0] if cp.target_roles else "").strip()
    secondary_roles = ", ".join(t.strip() for t in cp.target_roles[1:] if t.strip())

    core_stack = ", ".join(t.strip() for t in profile.core.tools if t.strip())
    secondary_stack = ", ".join(t.strip() for t in profile.secondary.tools if t.strip())

    sectors = ", ".join(s.strip() for s in profile.domain_focus.primary if s.strip())

    geo = profile.constraints.geography
    geo_parts: list[str] = []
    if geo.preferred:
        geo_parts.append(geo.preferred.strip())
    geo_parts.extend(p.strip() for p in geo.primary_regions if p.strip())
    geo_parts.extend(p.strip() for p in geo.acceptable_with_visa if p.strip())
    location = " | ".join(geo_parts)

    work_modes = ", ".join(
        m.strip() for m in profile.constraints.preferred_work_modes if m.strip()
    )
    if not work_modes:
        # Fall back to legacy preferences.preferred_work_modes mirror.
        work_modes = ", ".join(
            m.strip() for m in profile.preferences.preferred_work_modes if m.strip()
        )

    return (
        f"role: {target_role}\n"
        f"secondary_roles: {secondary_roles}\n"
        f"stack: {core_stack}\n"
        f"secondary_stack: {secondary_stack}\n"
        f"sectors: {sectors}\n"
        f"location: {location}\n"
        f"work_mode: {work_modes}\n"
        f"identity: {(cp.identity or '').strip()}"
    )


async def embed_profile(profile: CandidateProfile) -> list[float]:
    """Encode the profile via the shared fastembed handle.

    Re-uses :class:`core.semantic.embedder.FastEmbedEmbedder` so the
    process holds exactly one BGE-small-en-v1.5 model in RAM. The call
    runs the synchronous ONNX inference on a worker thread.

    Args:
        profile: Validated candidate profile.

    Returns:
        384-dim dense vector as a plain ``list[float]`` (the type
        pgvector adapts).
    """
    # Local import keeps this module importable without fastembed
    # installed (e.g. doc-only tooling).
    from core.semantic.embedder import FastEmbedEmbedder

    embedder = FastEmbedEmbedder()
    text_ = build_profile_text(profile)
    return await embedder.embed(text_)


# ---------------------------------------------------------------------------
# Embedding write hook
# ---------------------------------------------------------------------------


async def recompute_user_embedding(
    session: AsyncSession,
    *,
    user_id: UUID | str,
    profile: CandidateProfile,
) -> None:
    """Refresh ``users.profile_embedding`` for ``user_id``.

    Best-effort: an embedding-pipeline failure must not break the
    profile-commit flow it is hooked into. The caller wraps the call
    in a ``try/except`` and logs the failure; the LLM scoring path
    keeps working with a stale or NULL embedding.

    MT-557: the revision bump now lives in
    :func:`core.profile.revision.bump_user_revision` and runs BEFORE
    the embedding step. A fastembed cold-start crash no longer wedges
    the user's score cache forever.

    Args:
        session: Async SQLAlchemy session; the caller owns commit.
        user_id: ``users.id`` of the user whose embedding to refresh.
            Accepts both :class:`UUID` and ``str`` (the latter for
            CLI / script paths that already stringify).
        profile: Validated profile to embed.
    """
    # MT-557: bump revision FIRST so an embedding failure cannot skip
    # cache invalidation. The previous combined UPDATE meant a
    # fastembed cold-start crash left the user's stale scores wedged
    # past the next /score/run.
    from core.profile.revision import bump_user_revision

    await bump_user_revision(session, user_id=user_id)

    try:
        vec = await embed_profile(profile)
    except Exception:
        # Embedding failure is best-effort — keep going. The revision
        # bump is already committed at this point so re-scoring fires
        # on the next /score/run. Operators see the failure via the
        # caller's existing structured WARN.
        log.warning(
            "profile.embedding_refresh_failed user_id=%s (revision bump succeeded)",
            user_id,
            exc_info=True,
        )
        return

    # MT-559: refuse to persist a degenerate (zero-norm) vector. Such a
    # write would silently break every donor lookup — pgvector's cosine
    # distance returns NaN against a zero operand and the find_donor
    # threshold check evaluates to false unconditionally. Better to
    # leave the previous embedding in place than poison the column.
    if not any(float(x) for x in vec):
        log.warning(
            "profile.embedding_zero_vector user_id=%s skipping write",
            user_id,
        )
        return

    stmt = text(
        "UPDATE users SET profile_embedding = :emb WHERE id = :uid",
    ).bindparams(bindparam("emb", type_=Vector(_PROFILE_EMB_DIM)))
    await session.execute(stmt, {"emb": vec, "uid": str(user_id)})


# ---------------------------------------------------------------------------
# Donor lookup
# ---------------------------------------------------------------------------


async def find_donor(
    session: AsyncSession,
    *,
    user_id: UUID | str,
    job_id: int,
    threshold: float,
    tau_override: float | None = None,
) -> DonorMatch | None:
    """Return the most-similar donor for ``(user_id, job_id)`` or None.

    The donor must (a) have a non-NULL ``profile_embedding``, (b)
    already hold a ``job_scores`` row for ``job_id``, and (c) clear
    the effective cosine-similarity floor against the calling user.
    Tie-break: highest similarity first; on equal similarity the
    donor whose ``job_scores.updated_at`` is most recent wins (fresh
    evidence beats stale copies).

    The query relies on the partial HNSW index
    ``idx_users_profile_embedding_hnsw`` for the cosine ordering;
    the ``WHERE u.profile_embedding IS NOT NULL`` predicate matches
    the partial-index condition exactly so the planner can use it.

    Args:
        session: Async SQLAlchemy session.
        user_id: ``users.id`` of the calling user. May be a UUID or a
            string the driver can cast (legacy email-shaped IDs).
        job_id: ``job_listings.id`` we are scoring.
        threshold: Module-level cosine-similarity floor sourced from
            ``Settings.scoring.user_sim_threshold`` (default 0.92).
            Used when ``tau_override`` is ``None``.
        tau_override: Call-frame-only τ override for the MT-15 study
            sweep. When provided, this value gates the donor query
            instead of ``threshold``. MUST NOT mutate the module-level
            default — it lives on the call frame only and is invisible
            to every other concurrent caller.

    Returns:
        :class:`DonorMatch` with the chosen donor and their
        ``job_scores.id``; ``None`` when nobody qualifies (no other
        user, none above threshold, or the calling user has no
        embedding yet).
    """
    effective_threshold = tau_override if tau_override is not None else threshold
    # MT-122: ``js.user_id = u.id`` (both uuid post MT-38). The pre-MT-38
    # ``u.id::text`` cast yielded ``uuid = text`` and Postgres refuses
    # the comparison without an explicit cast on both sides. Bind
    # ``:user_id`` as ``uuid`` via ``CAST(... AS uuid)`` so the driver's
    # adaptation does not coerce it to text on strict installs.
    # MT-124: also require ``js.profile_revision = u.profile_revision``
    # so the donor's score is internally consistent with their current
    # profile snapshot. A donor whose profile flipped after the score
    # was computed is skipped.
    # MT-559: defensive guard against NaN cosine. pgvector returns NaN
    # for ``<=>`` when either operand is the zero vector; a fastembed
    # cold-start crash that wrote ``[0.0] * 384`` used to silently
    # drop every donor lookup ((NaN >= threshold) is always false, so
    # there was no log line). Adding ``vector_norm(...) > 0`` filters
    # both sides explicitly. Adding ``similarity = similarity`` guards
    # downstream SQL against NaN slipping through indexed paths.
    sql = text(
        """
        WITH me AS (
            SELECT profile_embedding AS emb
              FROM users
             WHERE id = CAST(:user_id AS uuid)
        )
        SELECT u.id              AS donor_user_id,
               js.id             AS donor_job_score_id,
               1 - (u.profile_embedding <=> me.emb) AS similarity
          FROM users u
          CROSS JOIN me
          JOIN job_scores js
            ON js.user_id = u.id
           AND js.job_id  = :job_id
           AND js.profile_revision = u.profile_revision
         WHERE u.id <> CAST(:user_id AS uuid)
           AND u.profile_embedding IS NOT NULL
           AND me.emb IS NOT NULL
           AND vector_norm(u.profile_embedding) > 0
           AND vector_norm(me.emb) > 0
           AND (1 - (u.profile_embedding <=> me.emb)) >= :threshold
           -- ``x = x`` is the canonical NaN-filter idiom; NaN is never
           -- equal to itself, so this drops rows where pgvector still
           -- returned NaN despite the norm guards above (defensive).
           AND (1 - (u.profile_embedding <=> me.emb))
               = (1 - (u.profile_embedding <=> me.emb))
         ORDER BY similarity DESC,
                  js.updated_at DESC
         LIMIT 1
        """,
    )
    result = await session.execute(
        sql,
        {
            "user_id": str(user_id),
            "job_id": int(job_id),
            "threshold": float(effective_threshold),
        },
    )
    row = result.first()
    if row is None:
        return None
    return DonorMatch(
        donor_user_id=UUID(str(row.donor_user_id)),
        similarity=float(row.similarity),
        donor_job_score_id=int(row.donor_job_score_id),
    )


# ---------------------------------------------------------------------------
# Donor score load + audit row write
# ---------------------------------------------------------------------------


# Score columns copied verbatim from the donor's ``job_scores`` row.
# Mirrors ``core.scoring.per_user._UPSERT_COLUMNS`` so a copy lands
# byte-for-byte on every numeric / textual axis the LLM populates.
#
# MT-554: extended with the MT-311 / MT-317 / MT-318 drawer payload
# (``reasoning_summary`` / ``match_evidence`` / ``dealbreaker_reason``)
# and the MT-16 cost-audit columns. Without these, the live-mode
# bypass landed a NULL drawer + zeroed cost ledger on every reused row.
_DONOR_COPY_COLUMNS: tuple[str, ...] = (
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
    # MT-554: drawer payload — short summary, evidence trail,
    # dealbreaker reason. The upsert wrapper coerces these into their
    # canonical shapes already; the donor SELECT just has to ask for
    # them so the dict carries non-None values into _donor_payload.
    "reasoning_summary",
    "match_evidence",
    "dealbreaker_reason",
    # MT-554: cost audit. Copying the donor's realised cost gives the
    # operator an honest "value of reuse" signal — the savings dashboard
    # used to read 0¢ for every reused row, masking the actual win.
    "model_used",
    "prompt_tokens",
    "completion_tokens",
    "cost_cents_actual",
    "cost_cents_charged",
)


async def load_donor_score(
    session: AsyncSession,
    *,
    donor_job_score_id: int,
) -> dict[str, Any]:
    """Fetch the donor's score columns as a plain dict.

    Returns an empty dict when the donor row has been deleted between
    the donor lookup and this fetch (rare race; the caller treats it
    as "no donor available" and falls through to the LLM path).

    Args:
        session: Async SQLAlchemy session.
        donor_job_score_id: PK from :class:`DonorMatch`.

    Returns:
        Dict of the score-bearing columns; keys match
        :class:`core.scoring.per_user.ScorePayload`.
    """
    # ``_DONOR_COPY_COLUMNS`` is a module-level static tuple — no
    # untrusted input ever reaches the query string. ``S608`` flagged
    # this as a SQLi shape; the value is constant at import time.
    cols = ", ".join(_DONOR_COPY_COLUMNS)
    stmt = text(f"SELECT {cols} FROM job_scores WHERE id = :id")  # noqa: S608
    result = await session.execute(stmt, {"id": int(donor_job_score_id)})
    row = result.mappings().first()
    if row is None:
        return {}
    payload = dict(row)
    # MT-913: NULL the donor's free-text columns at the cross-tenant
    # trust boundary. The donor's ``ai_model_reasoning`` /
    # ``tailoring_hint`` / ``reasoning_summary`` were generated against
    # the donor's :class:`CandidateProfile` and routinely echo donor
    # PII (name, employer, location) plus any prompt-injection text the
    # donor's identity field carried. ``strip_html`` (MT-126) only
    # removed markup — it had nothing to say about identity or
    # injection. Copying these columns into the consumer's row leaks
    # cross-tenant data into the score drawer.
    #
    # Numeric axes + cost ledger remain authoritative — the explicit
    # contract of the reuse path. Free-text gets blanked; the drawer
    # already renders a "No detailed reasoning available — donor reuse"
    # fallback. Future: regenerate per-tenant reasoning for Pro users
    # via a cheap one-shot summary against the cached numeric axes.
    payload["ai_model_reasoning"] = None
    payload["tailoring_hint"] = None
    payload["reasoning_summary"] = None
    # ``match_evidence`` is JSONB shaped {matched, missing, bonus} but
    # each list is LLM-generated free text against the donor profile —
    # carries the same PII / injection risk. Drop the donor's evidence
    # entirely; ``_coerce_evidence`` returns ``None`` for missing input
    # so the column lands NULL on the copy.
    payload["match_evidence"] = None
    return payload


async def audit_health(
    session: AsyncSession,
    *,
    sample_size: int,
) -> tuple[int, float | None]:
    """Return ``(row_count, mean_abs_disagreement)`` over the last N rows.

    MT-127: gating helper for the live-mode short-circuit. Reads the
    most recent ``score_reuse_audit`` rows and computes the mean
    absolute disagreement between the LLM and the donor copy. Used by
    :func:`core.scoring.per_user.score_and_persist` to refuse the
    bypass when either:

    * fewer than ``Settings.scoring.user_sim_min_audit_rows`` rows have
      accumulated yet; or
    * the rows that exist disagree on the unified axis by more than
      ``Settings.scoring.user_sim_max_disagreement`` on average.

    The query is cheap enough to run per-call: a partial index on
    ``score_reuse_audit(created_at DESC)`` keeps the LIMIT path fast.
    On any DB failure (table missing on a stale schema, transient
    error) the function returns ``(0, None)`` so the gate fails closed
    — i.e. the LLM path is taken and the bug never silently widens.

    Args:
        session: Async SQLAlchemy session.
        sample_size: Cap on the rows considered. Keeps the running
            mean responsive to recent audit shifts.

    Returns:
        Tuple of ``(rows_considered, mean_abs_delta_or_None)``.
        ``mean_abs_delta`` is ``None`` when no row carries a non-NULL
        ``agreement_delta`` (e.g. all LLM calls failed in the window).
    """
    sql = text(
        """
        SELECT agreement_delta
          FROM score_reuse_audit
         WHERE agreement_delta IS NOT NULL
         ORDER BY created_at DESC
         LIMIT :n
        """,
    )
    try:
        result = await session.execute(sql, {"n": int(sample_size)})
        deltas = [float(r[0]) for r in result.all()]
    except Exception as exc:
        log.info(
            "score_reuse_audit.health_query_failed err=%s",
            exc.__class__.__name__,
        )
        return 0, None
    if not deltas:
        return 0, None
    return len(deltas), sum(abs(d) for d in deltas) / len(deltas)


async def record_audit(
    session: AsyncSession,
    *,
    user_id: UUID | str,
    job_id: int,
    donor: DonorMatch,
    llm_unified: float | None,
    copied_unified: float,
) -> None:
    """Append one row to ``score_reuse_audit``.

    Called from the shadow-mode branch after both the LLM call and the
    donor lookup have completed for the same ``(user_id, job_id)``.
    ``agreement_delta`` is ``abs(llm - copied)`` when both values are
    present; ``None`` otherwise so an LLM failure still leaves the
    donor candidate visible to MT-15's analytics.

    Args:
        session: Async SQLAlchemy session; caller commits.
        user_id: Calling user (the one a copy would have been made for).
        job_id: ``job_listings.id`` under evaluation.
        donor: The :class:`DonorMatch` returned by :func:`find_donor`.
        llm_unified: LLM-derived ``unified_score``; ``None`` when the
            LLM call failed or yielded no unified value.
        copied_unified: Donor's ``unified_score`` (the value a live
            copy would have stamped onto the row).
    """
    delta: float | None = None
    if llm_unified is not None:
        delta = abs(float(llm_unified) - float(copied_unified))
    stmt = text(
        """
        INSERT INTO score_reuse_audit (
            user_id, job_id, donor_user_id,
            similarity, llm_score_unified,
            copied_score_unified, agreement_delta
        )
        VALUES (
            :user_id, :job_id, :donor_user_id,
            :similarity, :llm_unified,
            :copied_unified, :delta
        )
        """,
    )
    await session.execute(
        stmt,
        {
            "user_id": str(user_id),
            "job_id": int(job_id),
            "donor_user_id": str(donor.donor_user_id),
            "similarity": float(donor.similarity),
            "llm_unified": (float(llm_unified) if llm_unified is not None else None),
            "copied_unified": float(copied_unified),
            "delta": delta,
        },
    )


__all__ = (
    "DonorMatch",
    "audit_health",
    "build_profile_text",
    "embed_profile",
    "find_donor",
    "load_donor_score",
    "recompute_user_embedding",
    "record_audit",
)
