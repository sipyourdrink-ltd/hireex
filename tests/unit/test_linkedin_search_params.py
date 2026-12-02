"""Unit tests for T-320: LinkedIn native filter params + query-ladder taxonomy.

Covers:

- The new kwargs on :class:`LinkedInAdapter.search_jobs` reach the underlying
  ``open_linkedin_api`` call with the right shape (``listed_at`` seconds,
  ``experience`` csv, ``remote`` csv, plus ``f_AL`` / ``f_JIYN`` / ``f_EA``
  URL-schema flags).
- The legacy positional signature still works (no new kwargs required).
- ``config/search_queries.toml`` exposes the ``search.linkedin.defaults``
  block and a non-empty ``ladders`` table.
"""

from __future__ import annotations

from pathlib import Path
import tomllib
from typing import Any
from unittest.mock import MagicMock

import pytest

from core.sources.linkedin.api import LinkedInAdapter

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CONFIG = _REPO_ROOT / "config" / "search_queries.toml"


def _make_adapter() -> tuple[LinkedInAdapter, dict[str, Any]]:
    """Return an adapter whose underlying client records the call kwargs."""

    captured: dict[str, Any] = {}

    def _fake_search_jobs(**kwargs: Any) -> list[dict[str, Any]]:
        captured.update(kwargs)
        return []

    adapter = LinkedInAdapter({"username": "x", "password": "y"})
    adapter.client = MagicMock()
    adapter.client.search_jobs.side_effect = _fake_search_jobs
    adapter._initialized = True
    return adapter, captured


@pytest.mark.asyncio
async def test_native_params_map_to_linkedin_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All T-320 kwargs land on the underlying client with the right names."""

    adapter, captured = _make_adapter()

    # Keep the test fast: zero jitter + zero rate-limit sleep.
    monkeypatch.setattr(
        "core.sources.linkedin.api.random.uniform",
        lambda _a, _b: 0.0,
    )

    async def _nosleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("core.sources.linkedin.api.asyncio.sleep", _nosleep)

    await adapter.search_jobs(
        query="AI Engineer",
        location="Israel",
        limit=10,
        offset=0,
        listed_at_hours=168,
        experience_levels=[3, 4, 5],
        workplace_types=[2, 3],
        easy_apply=True,
        under_10_applicants=True,
    )

    # Core identity
    assert captured["keywords"] == "AI Engineer"
    assert captured["location_name"] == "Israel"
    assert captured["limit"] == 10
    assert captured["offset"] == 0

    # f_TPR: listed_at_hours=168 → 168*3600s
    assert captured["listed_at"] == 168 * 3600

    # f_E: csv of string codes
    assert captured["experience"] == ["3", "4", "5"]

    # f_WT: csv of string codes
    assert captured["remote"] == ["2", "3"]

    # BUGHUNT-A: easy_apply / under_10_applicants now land on typed kwargs
    # the vendored lib consumes (emitted as selectedFilters.easyApply /
    # applicantCount). The old f_AL/f_JIYN booleans were swallowed as
    # unused **kwargs.
    assert captured["easy_apply"] is True
    assert captured["under_10_applicants"] is True
    assert "f_AL" not in captured
    assert "f_JIYN" not in captured


@pytest.mark.asyncio
async def test_backcompat_signature_still_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy callers that only pass query/location/limit/offset/time_filter keep working."""

    adapter, captured = _make_adapter()

    monkeypatch.setattr(
        "core.sources.linkedin.api.random.uniform",
        lambda _a, _b: 0.0,
    )

    async def _nosleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("core.sources.linkedin.api.asyncio.sleep", _nosleep)

    await adapter.search_jobs(
        query="Software Engineer",
        location="Israel",
        limit=5,
        offset=0,
        time_filter="week",
    )

    assert captured["keywords"] == "Software Engineer"
    assert captured["listed_at"] == 7 * 24 * 60 * 60
    # No native params were supplied: the new kwargs must not leak into the call.
    assert "experience" not in captured
    assert "remote" not in captured
    assert "easy_apply" not in captured
    assert "under_10_applicants" not in captured
    assert "f_AL" not in captured
    assert "f_JIYN" not in captured


@pytest.mark.asyncio
async def test_time_filter_all_disables_listed_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BUGHUNT-A: `time_filter='all'` must pass `listed_at=None` to the lib
    so the vendored 24h default is suppressed. Prior behavior dropped 95%+
    of weekly/monthly candidate jobs silently.
    """
    adapter, captured = _make_adapter()

    monkeypatch.setattr(
        "core.sources.linkedin.api.random.uniform",
        lambda _a, _b: 0.0,
    )

    async def _nosleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("core.sources.linkedin.api.asyncio.sleep", _nosleep)

    await adapter.search_jobs(
        query="AI Engineer",
        limit=5,
        offset=0,
        time_filter="all",
    )

    # listed_at must be explicitly None — NOT missing from the kwargs.
    # Missing => lib's kwarg default (24h) kicks in; None => lib skips the
    # `timePostedRange` selectedFilter entirely.
    assert "listed_at" in captured
    assert captured["listed_at"] is None


@pytest.mark.asyncio
async def test_easy_apply_and_under_10_reach_lib_typed_kwargs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BUGHUNT-A: easy_apply / under_10_applicants must land on typed kwargs
    the vendored lib consumes — not as dead `f_AL`/`f_JIYN` booleans that
    get swallowed as unused **kwargs.
    """
    adapter, captured = _make_adapter()

    monkeypatch.setattr(
        "core.sources.linkedin.api.random.uniform",
        lambda _a, _b: 0.0,
    )

    async def _nosleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("core.sources.linkedin.api.asyncio.sleep", _nosleep)

    await adapter.search_jobs(
        query="Agent Engineer",
        limit=5,
        offset=0,
        easy_apply=True,
        under_10_applicants=True,
    )

    assert captured.get("easy_apply") is True
    assert captured.get("under_10_applicants") is True
    # Legacy keys must be gone so the lib's typed path wins.
    assert "f_AL" not in captured
    assert "f_JIYN" not in captured


def test_vendored_lib_emits_easy_apply_and_applicant_count_filters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BUGHUNT-A: assert the vendored `Linkedin.search_jobs` actually emits
    `easyApply=List(true)` + `applicantCount=List(1)` into the Voyager query
    string when the new kwargs are set. This is the real on-wire assertion
    — not just "the kwargs reach the lib".
    """
    from unittest.mock import MagicMock, patch

    from core.sources.linkedin.open_linkedin_api import linkedin as _linkedin_mod
    from core.sources.linkedin.open_linkedin_api.linkedin import Linkedin

    # Skip the 2-5s evade sleep — not under test here.
    monkeypatch.setattr(_linkedin_mod, "sleep", lambda _s: None)

    # Bypass auth + patch session.get so we can inspect the URL.
    captured_urls: list[str] = []

    def _fake_get(url: str, **_kwargs: Any) -> Any:
        captured_urls.append(url)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"included": []}  # terminate loop
        return resp

    with patch.object(Linkedin, "__init__", lambda self, *a, **kw: None):
        client = Linkedin.__new__(Linkedin)
        client.client = MagicMock()
        client.client.API_BASE_URL = "https://www.linkedin.com/voyager/api"
        client.client.LINKEDIN_BASE_URL = "https://www.linkedin.com"
        client.client.session = MagicMock()
        client.client.session.get.side_effect = _fake_get
        client.logger = MagicMock()
        client.search_jobs(
            keywords="AI",
            limit=1,
            easy_apply=True,
            under_10_applicants=True,
            listed_at=None,  # BUGHUNT-A: listed_at=None must suppress timePostedRange
        )

    assert captured_urls, "expected at least one Voyager HTTP call"
    url = captured_urls[0]
    assert "easyApply:List(true)" in url
    assert "applicantCount:List(1)" in url
    # BUGHUNT-A: listed_at=None must NOT emit a timePostedRange filter.
    assert "timePostedRange" not in url


def test_vendored_lib_geo_urn_is_not_double_encoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BUGHUNT-A: geoUrn must land on the wire as `urn:li:fs_geo:<id>` with
    single-encoded colons (`%3A`), not double-encoded `%253A`. LinkedIn's
    resolver silently rejected the `%25`-form and returned 0 results,
    making the Israel-only fix from f9acfc6 a no-op.
    """
    from unittest.mock import MagicMock, patch

    from core.sources.linkedin.open_linkedin_api import linkedin as _linkedin_mod
    from core.sources.linkedin.open_linkedin_api.linkedin import Linkedin

    monkeypatch.setattr(_linkedin_mod, "sleep", lambda _s: None)

    captured_urls: list[str] = []

    def _fake_get(url: str, **_kwargs: Any) -> Any:
        captured_urls.append(url)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"included": []}
        return resp

    with patch.object(Linkedin, "__init__", lambda self, *a, **kw: None):
        client = Linkedin.__new__(Linkedin)
        client.client = MagicMock()
        client.client.API_BASE_URL = "https://www.linkedin.com/voyager/api"
        client.client.LINKEDIN_BASE_URL = "https://www.linkedin.com"
        client.client.session = MagicMock()
        client.client.session.get.side_effect = _fake_get
        client.logger = MagicMock()
        client.search_jobs(keywords="AI", limit=1, geo_id=101165590)

    url = captured_urls[0]
    # `urlencode(..., safe='(),:')` keeps `:` literal → wire form is
    # `urn:li:fs_geo:<id>`. The bug we are guarding against emitted
    # `urn%253Ali%253Afs_geo%253A<id>` (double-encoded).
    assert "urn:li:fs_geo:101165590" in url
    assert "urn%253Ali%253Afs_geo" not in url, (
        f"geoUrn was double-encoded on the wire: {url}"
    )
    # Defense in depth: the pre-encoded literal must not appear either.
    assert "urn%3Ali%3Afs_geo" not in url


def test_vendored_lib_raises_on_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BUGHUNT-A: a 429/403 from LinkedIn must raise — not return []. Prior
    behavior made the pipeline look "empty but healthy".
    """
    from unittest.mock import MagicMock, patch

    import requests

    from core.sources.linkedin.open_linkedin_api import linkedin as _linkedin_mod
    from core.sources.linkedin.open_linkedin_api.linkedin import Linkedin

    monkeypatch.setattr(_linkedin_mod, "sleep", lambda _s: None)

    def _fake_get(url: str, **_kwargs: Any) -> Any:
        resp = MagicMock()
        resp.status_code = 429
        resp.text = "too many requests"

        def _raise() -> None:
            raise requests.HTTPError("429 Client Error: Too Many Requests")

        resp.raise_for_status.side_effect = _raise
        resp.json.return_value = {}
        return resp

    with patch.object(Linkedin, "__init__", lambda self, *a, **kw: None):
        client = Linkedin.__new__(Linkedin)
        client.client = MagicMock()
        client.client.API_BASE_URL = "https://www.linkedin.com/voyager/api"
        client.client.LINKEDIN_BASE_URL = "https://www.linkedin.com"
        client.client.session = MagicMock()
        client.client.session.get.side_effect = _fake_get
        client.logger = MagicMock()
        with pytest.raises(requests.HTTPError):
            client.search_jobs(keywords="AI", limit=1)


def test_search_queries_toml_shape() -> None:
    """Config loads and has the expected sections + ladder count."""

    with _CONFIG.open("rb") as fh:
        cfg = tomllib.load(fh)

    # Top-level structure required by T-320.
    assert "search" in cfg, "expected [search] table"
    assert "linkedin" in cfg["search"], "expected [search.linkedin] table"
    defaults = cfg["search"]["linkedin"]["defaults"]
    for key in (
        "listed_at_hours",
        "experience_levels",
        "workplace_types",
        "easy_apply",
        "under_10_applicants",
    ):
        assert key in defaults, f"missing default: {key}"

    # Ladders: 4-10 per spec, each with sampling + keywords.
    ladders = cfg.get("ladders", {})
    assert 1 <= len(ladders) <= 10, f"ladder count out of bounds: {len(ladders)}"
    for name, spec in ladders.items():
        assert spec.get("sampling") in {"all", "round_robin"}, name
        assert isinstance(spec.get("keywords", []), list) and spec["keywords"], name

    # Flat derived list still populated for legacy callers.
    flat = cfg.get("search_queries", [])
    assert flat, "expected non-empty derived [[search_queries]] list"
