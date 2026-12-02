"""Unit tests for the A-09 GitHub-contributor signal adapter."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from core.agents.adapters.github_contributor import (
    GithubContributorSignalAdapter,
)
from core.agents.metrics import reset_registry_for_tests

pytestmark = pytest.mark.asyncio

_API = "https://api.github.com"
_ORG = "acme"


class _AuditStub:
    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    async def write(
        self,
        *,
        event: str,
        ref_ids: dict[str, Any] | None = None,
        **_: Any,
    ) -> None:
        self.entries.append({"event": event, "ref_ids": ref_ids or {}})


class _StateStub:
    def __init__(
        self,
        *,
        cursor: datetime | None = None,
        existing_urls: set[str] | None = None,
    ) -> None:
        self._cursor = cursor
        self._existing = existing_urls or set()
        self.audit_log = _AuditStub()

    async def get_last_fired_ts(self, kind: str) -> datetime | None:
        return self._cursor

    async def signal_exists(
        self,
        *,
        url: str | None = None,
        raw_text: str | None = None,
    ) -> bool:
        return url in self._existing


@pytest.fixture(autouse=True)
def _reset_metrics() -> None:
    reset_registry_for_tests()


def _mount_members(logins: list[str]) -> None:
    respx.get(f"{_API}/orgs/{_ORG}/members").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"login": login, "html_url": f"https://github.com/{login}"}
                for login in logins
            ],
        ),
    )


def _mount_user(login: str, bio: str | None) -> None:
    respx.get(f"{_API}/users/{login}").mock(
        return_value=httpx.Response(
            200,
            json={"login": login, "bio": bio},
        ),
    )


@respx.mock
async def test_github_happy_path_filters_on_bio() -> None:
    """Only members whose bio mentions hiring keywords become signals."""
    _mount_members(["alice", "bob"])
    _mount_user("alice", "Hiring ML engineers at Acme — DM me")
    _mount_user("bob", "I just like rust")

    adapter = GithubContributorSignalAdapter(orgs=(_ORG,))
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert len(signals) == 1
    assert signals[0].url == "https://github.com/alice"
    assert signals[0].signal_strength == pytest.approx(0.50)


@respx.mock
async def test_github_404_on_members_audits_and_empty() -> None:
    """404 on the listing endpoint audits and yields no signals."""
    respx.get(f"{_API}/orgs/{_ORG}/members").mock(
        return_value=httpx.Response(404),
    )
    adapter = GithubContributorSignalAdapter(orgs=(_ORG,))
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert signals == []
    assert state.audit_log.entries[0]["ref_ids"]["status"] == 404


@respx.mock
async def test_github_cursor_filters_everything_if_future() -> None:
    """Cursor after ``now()`` suppresses every emission."""
    _mount_members(["alice"])
    _mount_user("alice", "Hiring engineers")

    adapter = GithubContributorSignalAdapter(orgs=(_ORG,))
    state = _StateStub(cursor=datetime(2099, 1, 1, tzinfo=UTC))

    signals = await adapter.fetch(state)

    assert signals == []


@respx.mock
async def test_github_dedup_via_signal_exists() -> None:
    """Pre-seeded URL is filtered."""
    _mount_members(["alice"])
    _mount_user("alice", "Hiring engineers now")

    adapter = GithubContributorSignalAdapter(orgs=(_ORG,))
    state = _StateStub(existing_urls={"https://github.com/alice"})

    signals = await adapter.fetch(state)

    assert signals == []
