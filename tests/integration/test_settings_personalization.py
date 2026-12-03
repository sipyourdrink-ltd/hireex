"""Integration tests for the T-508 personalization endpoints.

Covers:
- ``GET  /settings/personalization`` returns the documented shape against
  a fixture repo with every file permutation.
- ``POST /settings/generate/{key}`` returns a draft WITHOUT writing.
- ``POST /settings/commit/{key}`` writes the approved draft and flips
  the summary on the next read.
- ``POST /settings/generate/candidate_profile`` returns 400 (must use
  /settings/auto_profile).
- The 30 s TTL cache echoes ``cached=true`` on back-to-back reads and
  is invalidated by every commit.
- MT-367 — ``has_user_data`` flips when the DB EXISTS probe fires and
  the gate-bypass contract is satisfied even with default file state.

MT-91: live files are read from / written to ``users/{user_id}/...``;
the fixture pins a stable user_id so the route's per-user resolver can
find the seeded files. The shipped ``.example`` counterparts stay
shared under the scratch repo root.

Every test redirects the settings route + personalization module at a
``tmp_path`` repo so the developer's real ``config/`` and ``prompts/``
are never mutated. ``get_db`` is also overridden with an in-memory stub
so the route's MT-367 EXISTS probe never reaches a real Postgres.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.main import app
from api.routes import settings as settings_route
from core.db.models import User
from core.profile import io as profile_io
from core.settings import personalization as personalization_mod

_FIXTURE_USER_ID = UUID("00000000-0000-4000-8000-000000000091")


def _fixture_user() -> User:
    """Stable test actor — pin the UUID so per-user paths are predictable."""
    return User(
        id=_FIXTURE_USER_ID,
        email="mt91-test@example.com",
        is_admin=True,
        plan="pro",
    )


class _StubSession:
    """In-memory ``AsyncSession`` shim for the MT-367 EXISTS probe.

    Returns the configured boolean for every ``EXISTS(...)`` execution
    so the personalization route's ``has_user_data`` probe never opens
    a real Postgres connection from a test.
    """

    def __init__(self, has_user_data: bool = False) -> None:
        self.has_user_data = has_user_data

    async def execute(self, *_a: Any, **_kw: Any) -> Any:
        outer = self

        class _Result:
            def scalar(self) -> bool:
                return outer.has_user_data

        return _Result()

    async def commit(self) -> None:
        return None

    async def close(self) -> None:
        return None


async def _client() -> httpx.AsyncClient:
    """Spin an ASGITransport-bound client without touching the dev server."""
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
def fake_repo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Redirect every path the settings route touches at a scratch tree.

    MT-91: writes / reads land under ``users/{user_id}/...`` so the
    per-user routing is exercised end-to-end. ``.example`` files stay
    at the scratch repo root.
    """
    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)
    (repo / "prompts" / "system").mkdir(parents=True)
    user_root = repo / "users" / str(_FIXTURE_USER_ID)
    (user_root / "config").mkdir(parents=True)
    (user_root / "prompts").mkdir(parents=True)

    # Ship every .example so classify_one has a reference point.
    example_content = "EXAMPLE CONTENT - <placeholder>\n"
    for rel in (
        "config/candidate_profile.example.toml",
        "config/search_queries.example.toml",
        "config/ats_companies.example.toml",
        "prompts/score_job.example.md",
        "prompts/filter_job.example.md",
    ):
        (repo / rel).write_text(example_content, encoding="utf-8")

    # Also write minimal generator templates so /settings/generate/* does
    # not 500 on the template read.
    for rel, body in (
        (
            "prompts/system/generate_search_queries.md",
            "Profile:\n<profile_toml>\n",
        ),
        (
            "prompts/system/generate_ats_companies.md",
            "Profile:\n<profile_toml>\n",
        ),
        (
            "prompts/system/generate_score_prompt.md",
            "Profile:\n<profile_toml>\n",
        ),
        (
            "prompts/system/generate_filter_prompt.md",
            "Profile:\n<profile_toml>\n",
        ),
    ):
        (repo / rel).write_text(body, encoding="utf-8")

    # Pin the auth dep to a known UUID so the per-user resolver can
    # find the seeded scratch files.
    app.dependency_overrides[get_current_user] = _fixture_user

    # MT-367: stub the DB session so the EXISTS probe never reaches a
    # real Postgres. Defaults to ``has_user_data=False`` (genuinely
    # empty DB) — tests that exercise the bypass mutate
    # ``settings_route._test_db_stub.has_user_data`` directly.
    db_stub = _StubSession(has_user_data=False)
    settings_route._test_db_stub = db_stub  # type: ignore[attr-defined]

    async def _db_override() -> AsyncIterator[Any]:
        yield db_stub

    app.dependency_overrides[get_db] = _db_override

    monkeypatch.setattr(settings_route, "_REPO_ROOT", repo)
    monkeypatch.setattr(
        settings_route,
        "_USER_OVERRIDES_PATH",
        repo / "prompts" / "user" / "overrides.md",
    )
    # Live candidate profile path — kept on the LEGACY_DEFAULT layout
    # for the auto_profile / commit_profile single-tenant tests; the
    # T-508 personalization route reads from the per-user slot.
    live_profile_path = repo / "config" / "candidate_profile.toml"
    monkeypatch.setattr(profile_io, "DEFAULT_PROFILE_PATH", live_profile_path)
    import core.profile as profile_pkg

    monkeypatch.setattr(profile_pkg, "DEFAULT_PROFILE_PATH", live_profile_path)
    monkeypatch.setattr(
        settings_route,
        "DEFAULT_PROFILE_PATH",
        live_profile_path,
    )

    # Per-key generator templates stay shared under the fixture repo;
    # the live-target tuple's first slot is unused by the route now
    # because ``_resolve_live_target`` honours the per-user path
    # whenever the legacy override matches the production global.
    monkeypatch.setattr(
        settings_route,
        "_GENERATOR_TARGETS",
        {
            "search_queries": (
                repo / "config" / "search_queries.toml",
                repo / "prompts" / "system" / "generate_search_queries.md",
            ),
            "ats_companies": (
                repo / "config" / "ats_companies.toml",
                repo / "prompts" / "system" / "generate_ats_companies.md",
            ),
            "score_prompt": (
                repo / "prompts" / "score_job.md",
                repo / "prompts" / "system" / "generate_score_prompt.md",
            ),
            "filter_prompt": (
                repo / "prompts" / "filter_job.md",
                repo / "prompts" / "system" / "generate_filter_prompt.md",
            ),
        },
    )
    # Drop cache so sibling tests do not see stale hits.
    settings_route._PERSONALIZATION_CACHE.clear()
    yield repo
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_db, None)
    if hasattr(settings_route, "_test_db_stub"):
        delattr(settings_route, "_test_db_stub")


def _user_rel(key: str) -> str:
    """Return the per-user relative path for ``key`` (MT-91)."""
    mapping = {
        "candidate_profile": "config/candidate_profile.toml",
        "search_queries": "config/search_queries.toml",
        "ats_companies": "config/ats_companies.toml",
        "score_prompt": "prompts/score_job.md",
        "filter_prompt": "prompts/filter_job.md",
    }
    return f"users/{_FIXTURE_USER_ID}/{mapping[key]}"


def _write_personalized(repo: Path, key: str) -> None:
    """Make ``key``'s per-user live file different from the example."""
    target = repo / _user_rel(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "TOTALLY TUNED CONTENT FOR THE USER\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# GET /settings/personalization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_personalization_default_when_nothing_tuned(
    fake_repo: Path,
) -> None:
    async with await _client() as client:
        resp = await client.get("/settings/personalization")
    assert resp.status_code == 200
    body = resp.json()
    assert body["summary"]["status"] == "default"
    assert body["summary"]["personalized_count"] == 0
    assert [f["key"] for f in body["files"]] == [
        "candidate_profile",
        "score_prompt",
        "filter_prompt",
        "search_queries",
        "ats_companies",
    ]
    assert body["role_headline"] == "—"
    # MT-367 default: empty disk + empty DB → has_user_data is False so
    # the gate's bypass condition stays false and a brand-new user is
    # still redirected into the wizard.
    assert body["has_user_data"] is False


@pytest.mark.asyncio
async def test_personalization_has_user_data_bypass(fake_repo: Path) -> None:
    """MT-367 — DB-state bypass for SQL-imported / hydrated accounts.

    The user's per-user files are still default (no upload UI run), but
    the DB EXISTS probe finds rows in ``job_scores`` (or a non-NULL
    ``profile_embedding``). The route must surface ``has_user_data=True``
    so the OnboardingGate's bypass condition is satisfied and the user
    lands on ``/triage`` instead of being punted into ``/onboarding``.
    """
    # Flip the stub so the EXISTS query reports a hydrated user.
    settings_route._test_db_stub.has_user_data = True  # type: ignore[attr-defined]
    # Cache may carry the prior fixture's payload — drop it so the next
    # read recomputes against the flipped stub.
    settings_route._PERSONALIZATION_CACHE.clear()

    async with await _client() as client:
        resp = await client.get("/settings/personalization")
    assert resp.status_code == 200
    body = resp.json()
    # File state is still default — the user never ran the upload UI.
    assert body["summary"]["status"] == "default"
    # But the DB confirms hydration → bypass fires.
    assert body["has_user_data"] is True
    # The gate's bypass takes the OR of skipped_onboarding + has_user_data
    # + ultra-admin; this test asserts the new signal is wired through
    # to the wire shape.
    assert body.get("skipped_onboarding") is False  # type: ignore[union-attr]
    # ``users/<id>`` directory still empty — sanity check that we
    # didn't accidentally write something.
    assert not (
        fake_repo
        / "users"
        / str(_FIXTURE_USER_ID)
        / "config"
        / "candidate_profile.toml"
    ).exists()


@pytest.mark.asyncio
async def test_personalization_partial(fake_repo: Path) -> None:
    _write_personalized(fake_repo, "candidate_profile")
    async with await _client() as client:
        resp = await client.get("/settings/personalization")
    body = resp.json()
    assert body["summary"]["status"] == "partial"
    assert body["summary"]["personalized_count"] == 1


@pytest.mark.asyncio
async def test_personalization_fully_personalized(fake_repo: Path) -> None:
    for key in (
        "candidate_profile",
        "score_prompt",
        "filter_prompt",
        "search_queries",
        "ats_companies",
    ):
        _write_personalized(fake_repo, key)
    # Replace the per-user candidate_profile (MT-91: the route reads
    # users/<id>/..., never the legacy global file) with a real TOML so
    # role_headline works.
    (fake_repo / _user_rel("candidate_profile")).write_text(
        '[candidateProfile]\nrole_titles = ["Applied AI"]\n',
        encoding="utf-8",
    )
    async with await _client() as client:
        resp = await client.get("/settings/personalization")
    body = resp.json()
    assert body["summary"]["status"] == "personalized"
    assert body["role_headline"] == "Applied AI"


@pytest.mark.asyncio
async def test_personalization_is_cached_30s(fake_repo: Path) -> None:
    """Back-to-back GETs hit the TTL cache; the second echoes cached=true."""
    async with await _client() as client:
        first = await client.get("/settings/personalization")
        second = await client.get("/settings/personalization")
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["cached"] is False
    assert second.json()["cached"] is True
    # Writing bypass: mutate disk then manually clear the cache the
    # commit path would clear.
    _write_personalized(fake_repo, "candidate_profile")
    settings_route._PERSONALIZATION_CACHE.clear()
    async with await _client() as client:
        third = await client.get("/settings/personalization")
    assert third.json()["cached"] is False
    assert third.json()["summary"]["status"] == "partial"


# ---------------------------------------------------------------------------
# /settings/generate/{key} — must NOT write
# ---------------------------------------------------------------------------


@pytest.fixture
def stub_openrouter(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Swap ``OpenRouterBackend.complete_text_chain`` with a deterministic stub."""
    calls: dict[str, Any] = {"count": 0, "last_prompt": None}

    async def _fake_text_chain(
        self: Any,
        *,
        prompt: str,
        max_tokens: int = 4000,
        temperature: float = 0.2,
        chain: object = None,
        validate: object = None,
        per_tier_timeout_s: object = None,
    ) -> tuple[str, str, int]:
        calls["count"] += 1
        calls["last_prompt"] = prompt
        return ("GENERATED DRAFT\n", "stub/model", 42)

    async def _fake_aclose(self: Any) -> None:
        return None

    from core.llm.backends.openrouter import OpenRouterBackend

    monkeypatch.setattr(
        OpenRouterBackend,
        "complete_text_chain",
        _fake_text_chain,
    )
    monkeypatch.setattr(OpenRouterBackend, "aclose", _fake_aclose)
    # Generator calls run on the user's own key (no operator fallback);
    # give the fixture user one.
    monkeypatch.setattr(
        "core.llm.backends.openrouter.load_user_settings",
        lambda *_a, **_kw: {"openrouter_api_key": "sk-user-test-unused"},
    )
    return calls


@pytest.mark.asyncio
async def test_generate_never_writes(
    fake_repo: Path,
    stub_openrouter: dict[str, Any],
) -> None:
    # Need a personalized profile present on disk so the helper can
    # template-build the prompt; the route refuses a profile that is not
    # valid TOML (422), so write a parseable one.
    (fake_repo / _user_rel("candidate_profile")).write_text(
        '[candidateProfile]\nrole_titles = ["Backend Engineer"]\n',
        encoding="utf-8",
    )
    # Per-user search queries live file absent.
    user_live_path = fake_repo / _user_rel("search_queries")
    legacy_path = fake_repo / "config" / "search_queries.toml"
    assert not user_live_path.exists()
    assert not legacy_path.exists()
    async with await _client() as client:
        resp = await client.post("/settings/generate/search_queries")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["draft_content"] == "GENERATED DRAFT\n"
    assert body["model_used"] == "stub/model"
    assert body["tokens_spent"] == 42
    # CRITICAL: the generate path never writes to disk.
    assert not user_live_path.exists()
    assert not legacy_path.exists()


@pytest.mark.asyncio
async def test_generate_candidate_profile_rejected(
    fake_repo: Path,
) -> None:
    async with await _client() as client:
        resp = await client.post("/settings/generate/candidate_profile")
    assert resp.status_code == 400
    assert "auto_profile" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_generate_unknown_key(fake_repo: Path) -> None:
    async with await _client() as client:
        resp = await client.post("/settings/generate/does_not_exist")
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# /settings/commit/{key} — writes and flips status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_commit_writes_and_flips_status(
    fake_repo: Path,
) -> None:
    async with await _client() as client:
        resp = await client.post(
            "/settings/commit/ats_companies",
            json={"content": '[greenhouse]\nslugs = ["anthropic"]\n'},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "personalized"
    assert body["bytes_written"] > 0
    # MT-91: per-user write path, not the global config/.
    user_path = fake_repo / _user_rel("ats_companies")
    assert user_path.read_text().startswith("[greenhouse]")
    # The legacy global must remain untouched so userA's commit cannot
    # corrupt userB's file.
    assert not (fake_repo / "config" / "ats_companies.toml").exists()

    async with await _client() as client:
        poll = await client.get("/settings/personalization")
    files = {f["key"]: f["status"] for f in poll.json()["files"]}
    assert files["ats_companies"] == "personalized"


@pytest.mark.asyncio
async def test_commit_rejects_oversize(fake_repo: Path) -> None:
    huge = "x" * (20 * 1024)
    async with await _client() as client:
        resp = await client.post(
            "/settings/commit/ats_companies",
            json={"content": huge},
        )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_commit_candidate_profile_rejected(
    fake_repo: Path,
) -> None:
    """The profile commit path is /settings/commit_profile, not here."""
    async with await _client() as client:
        resp = await client.post(
            "/settings/commit/candidate_profile",
            json={"content": "anything"},
        )
    assert resp.status_code == 400
    assert "auto_profile" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# classify_files smoke through the HTTP layer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_http_layer_reports_every_key(fake_repo: Path) -> None:
    async with await _client() as client:
        resp = await client.get("/settings/personalization")
    keys = [f["key"] for f in resp.json()["files"]]
    for expected in personalization_mod.FILE_KEYS:
        assert expected in keys
