"""JobSpy DataFrame -> raw-dict normalization.

:func:`df_to_raw_jobs` turns a ``pandas.DataFrame`` returned by
``jobspy.scrape_jobs`` into a list of plain dicts shaped to match the
:class:`core.db.models.JobListing` constructor. The adapter layer
treats these dicts as opaque raw rows; the final pydantic validation
happens later in ``parse_job_listing``.

JobSpy 1.1.80 DataFrame columns (stable): ``id``, ``title``, ``company``,
``location``, ``job_url``, ``description``, ``date_posted``,
``job_type``, ``compensation``, ``is_remote``, ``company_industry``,
``company_logo``. Missing columns are tolerated - we use
``row.get`` throughout.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC
import logging
import math
from typing import Any

log = logging.getLogger(__name__)

# Subset of JobSpy columns we mirror into ``raw_payload.jobspy`` for
# later debugging / audit. Kept small to avoid bloating the JSONB row.
_RAW_KEYS: tuple[str, ...] = (
    "id",
    "site",
    "company_industry",
    "job_type",
    "compensation",
    "company_logo",
    "company_url",
    "date_posted",
)


def _is_nullish(value: Any) -> bool:
    """Return True for ``None``/``NaN``/pandas ``NaT``.

    JobSpy mixes numpy ``float('nan')`` and ``pandas.NaT`` in the same
    column when upstream data is missing; both coerce to a truthy
    object, so we test them explicitly.
    """
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    # pandas.NaT and numpy sentinels advertise themselves via ``pd.isna``;
    # import lazily so this module stays importable without pandas when
    # the extras are missing (defensive - adapter.py has already
    # guarded, but normalize.py might be unit-tested in isolation).
    try:
        import pandas as pd  # type: ignore
    except ImportError:  # pragma: no cover - extras absent
        return False
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _clean_str(value: Any) -> str:
    """Coerce a cell to a trimmed string; nullish -> empty string."""
    if _is_nullish(value):
        return ""
    return str(value).strip()


def _coerce_posting_date(value: Any) -> Any:
    """Normalize JobSpy's ``date_posted`` cell → tz-aware datetime.

    The ``JobListing`` model's ``ensure_timezone_aware`` validator
    returns ``None`` for anything that's not already a ``datetime``
    instance (bug hunt A #3), so we parse strings here instead of
    shipping ISO-8601 downstream.
    """
    from datetime import date, datetime

    if _is_nullish(value):
        return None
    # pandas.Timestamp inherits datetime; handle both via ``.to_pydatetime``.
    if hasattr(value, "to_pydatetime"):
        try:
            value = value.to_pydatetime()
        except Exception:
            return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        # ISO-8601 with / without timezone.
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def _json_safe(value: Any) -> Any:
    """Coerce a pandas/numpy/datetime cell into a JSON-serializable form.

    JSONB-bound columns are persisted via asyncpg's default JSON encoder,
    which rejects ``datetime.date``/``datetime.datetime``, pandas
    ``Timestamp``/``NaT``, and numpy scalars. Stringify dates and
    timestamps to ISO-8601, map nullish sentinels to ``None``, and leave
    primitive JSON types untouched.
    """
    from datetime import date, datetime

    if _is_nullish(value):
        return None
    if hasattr(value, "to_pydatetime"):
        try:
            value = value.to_pydatetime()
        except Exception:
            return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return str(value)


def _map_work_type(row: Mapping[str, Any]) -> str:
    """Fold JobSpy location hints into our ``WorkType`` enum tokens.

    Returns one of ``remote`` / ``hybrid`` / ``onsite`` — lowercase to match
    the ``WorkType`` Pydantic enum values directly.
    """
    if bool(row.get("is_remote")):
        return "remote"
    loc = _clean_str(row.get("location")).lower()
    if "remote" in loc:
        return "remote"
    if "hybrid" in loc:
        return "hybrid"
    return "onsite"


def _row_items(df: Any) -> Iterable[Mapping[str, Any]]:
    """Yield per-row mappings from a pandas DataFrame.

    Using ``to_dict(orient='records')`` sidesteps the positional
    ``iterrows()`` overhead and gives us real dicts that support
    ``.get`` with defaults.
    """
    try:
        records = df.to_dict(orient="records")
    except AttributeError:
        # Not a DataFrame - best-effort fallback for tests that pass
        # in a plain list of dicts.
        records = list(df)
    return records


def df_to_raw_jobs(df: Any, source: str) -> list[dict[str, Any]]:
    """Convert a JobSpy DataFrame to ``JobListing``-shaped dicts.

    Args:
        df: DataFrame returned by ``jobspy.scrape_jobs`` (may be
            ``None`` when the call errored out upstream).
        source: Registry key of the adapter producing these rows
            (e.g. ``"jobspy_indeed"``). Used as the row's ``source``
            column and as the prefix on ``external_id``.

    Returns:
        List of dicts suitable for ``JobListing(**d)`` construction.
        Rows with no ``id`` *and* no ``job_url`` are skipped as they
        have no stable identity.
    """
    if df is None:
        return []
    try:
        if len(df) == 0:
            return []
    except TypeError:
        # Some mock objects don't implement ``__len__``; let the
        # iteration below short-circuit naturally.
        pass

    out: list[dict[str, Any]] = []
    # Tallies for loud cycle-summary surfacing. Silent drops used to mask
    # "fetched=0 everywhere" cycles when a site returned rows without
    # descriptions (e.g. jobspy_google for most aggregated results).
    dropped_no_id = 0
    dropped_empty_title = 0
    dropped_empty_desc = 0
    dropped_empty_url = 0
    for row in _row_items(df):
        ext_raw = _clean_str(row.get("id")) or _clean_str(row.get("job_url"))
        if not ext_raw:
            dropped_no_id += 1
            continue
        title = _clean_str(row.get("title"))
        description = _clean_str(row.get("description"))
        url = _clean_str(row.get("job_url"))
        # JobListing validators reject empty title/description/url; count
        # each reason separately so operators can tell "site starves us on
        # descriptions" from "site returns malformed rows".
        if not title:
            dropped_empty_title += 1
            continue
        if not description:
            dropped_empty_desc += 1
            continue
        if not url:
            dropped_empty_url += 1
            continue
        raw_payload = {
            "jobspy": {k: _json_safe(row.get(k)) for k in _RAW_KEYS if k in row},
        }
        out.append(
            {
                "external_id": f"{source}:{ext_raw}"[:100],
                "source": source,
                "role_title": title[:500],
                "company_title": _clean_str(row.get("company"))[:200],
                "role_location": _clean_str(row.get("location"))[:200],
                "role_description": description,
                "job_posting_url": url[:2000],
                "posting_date": _coerce_posting_date(row.get("date_posted")),
                "work_type": _map_work_type(row),
                "raw_payload": raw_payload,
            },
        )
    total_dropped = (
        dropped_no_id + dropped_empty_title + dropped_empty_desc + dropped_empty_url
    )
    if total_dropped:
        # Promote to WARNING when the site dropped >= 50% of rows so
        # "jobspy_google fetched=0" turns into an actionable log line
        # instead of a silent black hole in the cycle summary.
        try:
            denom = len(df)  # type: ignore[arg-type]
        except TypeError:
            denom = total_dropped + len(out)
        log_fn = log.warning if denom and total_dropped / denom >= 0.5 else log.info
        log_fn(
            "jobspy normalize source=%s kept=%d dropped=%d "
            "(no_id=%d, empty_title=%d, empty_desc=%d, empty_url=%d)",
            source,
            len(out),
            total_dropped,
            dropped_no_id,
            dropped_empty_title,
            dropped_empty_desc,
            dropped_empty_url,
        )
    return out
