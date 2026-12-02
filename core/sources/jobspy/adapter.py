"""JobSpy-backed providers (Indeed, Glassdoor, Google Jobs, ZipRecruiter,
Bayt, Naukri).

Each public board is registered as a *separate* :class:`SourceAdapter`
subclass so ``/settings`` can flip them independently. All six share
:class:`_JobSpyBase`, which dispatches to ``jobspy.scrape_jobs`` with
the appropriate ``site_name``.

The ``jobspy`` and ``pandas`` imports are guarded so the module stays
importable when the optional extras are missing (see
``core.sources.__init__`` lazy-import block). ``initialize()`` raises
a loud :class:`RuntimeError` in that case, which the ingest flow
surfaces to the operator.
"""

from __future__ import annotations

import asyncio
import logging
from typing import ClassVar

try:
    from jobspy import scrape_jobs as _scrape  # type: ignore[import-not-found]
except ImportError:  # extras 'jobspy' not installed
    _scrape = None  # type: ignore[assignment]

from core.db.models import JobListing
from core.sources.base import SourceAdapter
from core.sources.jobspy.normalize import df_to_raw_jobs
from core.sources.registry import register_source

log = logging.getLogger(__name__)

_EXTRAS_HINT = (
    "extras 'jobspy' not installed - run `pip install -e '.[jobspy]'` "
    "or disable this source in /settings"
)


# JobSpy's per-site country parameter accepts a narrow whitelist. When
# the HireEx location string maps to one of these, we pass it through;
# otherwise the caller's label goes into ``location=`` and
# ``country_indeed`` falls back to "usa" (the one value Indeed /
# Glassdoor / ZipRecruiter all accept without erroring).
_LOCATION_TO_COUNTRY: dict[str, str] = {
    "United Kingdom": "uk",
    "UK": "uk",
    "London": "uk",
    "England": "uk",
    "United States": "usa",
    "USA": "usa",
    "US": "usa",
    "Canada": "canada",
    "Australia": "australia",
    "Germany": "germany",
    "Berlin": "germany",
    "France": "france",
    "Paris": "france",
    "Netherlands": "netherlands",
    "Spain": "spain",
    "Italy": "italy",
    "Portugal": "portugal",
    "Ireland": "ireland",
    "Switzerland": "switzerland",
    "Sweden": "sweden",
    "Denmark": "denmark",
    "Norway": "norway",
    "Finland": "finland",
    "Austria": "austria",
    "Belgium": "belgium",
    "Poland": "poland",
    "Czech Republic": "czech republic",
    "Czechia": "czech republic",
    "Romania": "romania",
    "Israel": "israel",
    "IL": "israel",
    "Tel Aviv": "israel",
    "New Zealand": "new zealand",
    "Singapore": "singapore",
    "Japan": "japan",
    "India": "india",
    # jobspy.model.Country advertises ``UNITEDARABEMIRATES`` as a first-class
    # entry; previously we routed UAE/Dubai to "worldwide", which silently
    # dropped country-scoped UAE results to the generic worldwide bucket.
    "United Arab Emirates": "united arab emirates",
    "UAE": "united arab emirates",
    "Dubai": "united arab emirates",
}


def _country_for(location: str | None) -> str:
    """Map a HireEx location label → JobSpy ``country_indeed`` value.

    Exact match first; then substring scan (longest-key-first) so
    "Berlin, Germany" routes to "germany" instead of silently falling
    back to "usa" (bug A #6). Returns "worldwide" on miss — Indeed /
    Google accept it; Glassdoor rejects it and is handled by the
    outer try/except in the adapter.
    """
    if not location:
        return "worldwide"
    stripped = location.strip()
    if stripped in _LOCATION_TO_COUNTRY:
        return _LOCATION_TO_COUNTRY[stripped]
    haystack = stripped.lower()
    # Longest key first so "United Arab Emirates" matches before "United".
    for key in sorted(_LOCATION_TO_COUNTRY, key=len, reverse=True):
        if key.lower() in haystack:
            return _LOCATION_TO_COUNTRY[key]
    return "worldwide"


class _JobSpyBase(SourceAdapter):
    """Shared JobSpy call path; subclasses pin ``site_name``.

    Subclasses must set both :attr:`source_name` (our registry key)
    and :attr:`site_name` (the string JobSpy uses for the board).
    """

    source_name: ClassVar[str] = ""
    site_name: ClassVar[str] = ""
    display_label: ClassVar[str] = ""
    requires_auth: ClassVar[bool] = False
    # Per-subclass cache of ``country_indeed`` tokens the remote board has
    # refused with "not available for X". Populated at runtime on the first
    # refusal; re-checked as an O(1) short-circuit on subsequent calls.
    _unsupported_countries: ClassVar[set[str]] = set()

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        # Give every subclass its own set so Glassdoor's refusals don't
        # bleed into Indeed's memo and vice versa.
        cls._unsupported_countries = set()

    async def initialize(self) -> None:
        """Verify extras are importable; no network I/O."""
        if _scrape is None:
            raise RuntimeError(f"{self.source_name}: {_EXTRAS_HINT}")

    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """Run a synchronous JobSpy call off the event loop.

        Args:
            query: Free-text search term (role title, keywords).
            location: Location filter; empty -> ``"Remote"``.
            limit: Passed as ``results_wanted`` - JobSpy treats it as
                an upper bound, not a guarantee.

        Returns:
            List of raw dicts shaped for :meth:`parse_job_listing`.
        """
        if _scrape is None:
            raise RuntimeError(f"{self.source_name}: {_EXTRAS_HINT}")

        country = _country_for(location)

        def _call():
            return _scrape(
                site_name=[self.site_name],
                search_term=query,
                location=location or "Remote",
                results_wanted=limit,
                hours_old=168,  # 7-day window, matches LinkedIn f_TPR default
                country_indeed=country,
                description_format="markdown",
                verbose=0,
            )

        # Short-circuit countries this board has previously rejected.
        # Glassdoor (and a handful of regional boards) only serve a fixed
        # set of locales; every other country raises "not available for X".
        # Once we've seen the refusal once, there's no point paying the
        # round-trip on every subsequent cycle — we cache the country token
        # in a per-subclass set and skip silently.
        if country in type(self)._unsupported_countries:
            log.debug(
                "jobspy skip site=%s country=%s (previously unsupported)",
                self.site_name,
                country,
            )
            return []

        try:
            df = await asyncio.to_thread(_call)
        except Exception as exc:
            msg = str(exc)
            if "not available for" in msg.lower():
                # Remember the country so we don't hit this path again.
                type(self)._unsupported_countries.add(country)
                log.info(
                    "jobspy site=%s does not cover country=%s; skipping future calls",
                    self.site_name,
                    country,
                )
                return []
            log.warning(
                "jobspy scrape failed site=%s query=%r loc=%r: %s",
                self.site_name,
                query,
                location,
                exc,
            )
            return []
        return df_to_raw_jobs(df, source=self.source_name)

    async def get_job_details(self, job_id: str) -> dict:
        """No-op - JobSpy emits full JDs inside ``search_jobs``."""
        return {}

    def parse_job_listing(self, raw_data: dict) -> JobListing:
        """Construct a :class:`JobListing` from a normalized raw dict.

        :mod:`normalize` has already performed field-name mapping and
        length clipping; pydantic handles final validation.
        """
        return JobListing(**raw_data)


@register_source
class JobSpyIndeed(_JobSpyBase):
    """Indeed via JobSpy - worldwide coverage, highest row volume."""

    source_name: ClassVar[str] = "jobspy_indeed"
    site_name: ClassVar[str] = "indeed"
    display_label: ClassVar[str] = "Indeed (JobSpy)"


@register_source
class JobSpyGlassdoor(_JobSpyBase):
    """Glassdoor via JobSpy - salary / review signal overlay."""

    source_name: ClassVar[str] = "jobspy_glassdoor"
    site_name: ClassVar[str] = "glassdoor"
    display_label: ClassVar[str] = "Glassdoor (JobSpy)"


@register_source
class JobSpyGoogle(_JobSpyBase):
    """Google Jobs aggregated results via JobSpy."""

    source_name: ClassVar[str] = "jobspy_google"
    site_name: ClassVar[str] = "google"
    display_label: ClassVar[str] = "Google Jobs"


@register_source
class JobSpyZipRecruiter(_JobSpyBase):
    """ZipRecruiter via JobSpy - US-heavy board."""

    source_name: ClassVar[str] = "jobspy_ziprecruiter"
    site_name: ClassVar[str] = "zip_recruiter"
    display_label: ClassVar[str] = "ZipRecruiter (JobSpy)"


@register_source
class JobSpyBayt(_JobSpyBase):
    """Bayt via JobSpy - MENA market coverage."""

    source_name: ClassVar[str] = "jobspy_bayt"
    site_name: ClassVar[str] = "bayt"
    display_label: ClassVar[str] = "Bayt (JobSpy)"


@register_source
class JobSpyNaukri(_JobSpyBase):
    """Naukri via JobSpy - India market coverage."""

    source_name: ClassVar[str] = "jobspy_naukri"
    site_name: ClassVar[str] = "naukri"
    display_label: ClassVar[str] = "Naukri (JobSpy)"
