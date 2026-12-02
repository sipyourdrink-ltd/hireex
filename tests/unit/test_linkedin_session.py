"""Unit tests for :mod:`core.sources.linkedin.session`.

No real Playwright / HTTP traffic — ``login_interactive`` is mocked by
monkey-patching :meth:`LinkedInSession._import_playwright`.
"""

from __future__ import annotations

import json
from pathlib import Path
import stat
import sys
from typing import Any

import pytest

import core.sources.linkedin.session as session_mod
from core.sources.linkedin.session import (
    DEFAULT_USER_AGENT,
    LinkedInSession,
    LinkedInSessionError,
    build_xli_track_header,
    csrf_from_jsessionid,
)

# ---------------------------------------------------------------------------
# Save / load round-trip + perms
# ---------------------------------------------------------------------------


def test_save_then_load_roundtrips_cookies(tmp_path: Path) -> None:
    path = tmp_path / "linkedin_session.json"
    sess = LinkedInSession(session_path=path)
    sess.requests_session.cookies.set("li_at", "abc123", domain=".linkedin.com")
    sess.requests_session.cookies.set(
        "JSESSIONID",
        '"ajax:1234567890"',
        domain=".linkedin.com",
    )
    sess.save(meta={"note": "roundtrip"})

    assert path.exists()
    raw = json.loads(path.read_text())
    assert raw["cookies"]["li_at"] == "abc123"
    assert raw["meta"]["note"] == "roundtrip"

    reloaded = LinkedInSession(session_path=path)
    assert reloaded.load() is True
    assert reloaded.cookie_value("li_at") == "abc123"
    assert reloaded.cookie_value("JSESSIONID") == '"ajax:1234567890"'


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions only")
def test_save_chmods_cookie_file_to_0o600(tmp_path: Path) -> None:
    path = tmp_path / "linkedin_session.json"
    sess = LinkedInSession(session_path=path)
    sess.requests_session.cookies.set("li_at", "xyz", domain=".linkedin.com")
    sess.save()

    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode == 0o600, f"expected 0o600, got {oct(mode)}"


def test_load_missing_returns_false_by_default(tmp_path: Path) -> None:
    sess = LinkedInSession(session_path=tmp_path / "none.json")
    assert sess.load() is False


def test_load_missing_required_raises(tmp_path: Path) -> None:
    sess = LinkedInSession(session_path=tmp_path / "none.json")
    with pytest.raises(LinkedInSessionError):
        sess.load(required=True)


def test_load_corrupted_file_raises(tmp_path: Path) -> None:
    path = tmp_path / "linkedin_session.json"
    path.write_text("{not json", encoding="utf-8")
    sess = LinkedInSession(session_path=path)
    with pytest.raises(LinkedInSessionError):
        sess.load()


# ---------------------------------------------------------------------------
# CSRF / auth helpers
# ---------------------------------------------------------------------------


def test_csrf_from_jsessionid_strips_quotes() -> None:
    assert csrf_from_jsessionid('"ajax:42"') == "ajax:42"
    assert csrf_from_jsessionid(None) is None
    assert csrf_from_jsessionid("") is None


def test_refresh_csrf_reads_jsessionid_cookie(tmp_path: Path) -> None:
    sess = LinkedInSession(session_path=tmp_path / "s.json")
    sess.requests_session.cookies.set(
        "JSESSIONID",
        '"ajax:987654"',
        domain=".linkedin.com",
    )
    assert sess.refresh_csrf() == "ajax:987654"


def test_is_authenticated_requires_li_at(tmp_path: Path) -> None:
    sess = LinkedInSession(session_path=tmp_path / "s.json")
    assert sess.is_authenticated() is False
    sess.requests_session.cookies.set("li_at", "cookie", domain=".linkedin.com")
    assert sess.is_authenticated() is True


def test_auth_summary_masks_values(tmp_path: Path) -> None:
    sess = LinkedInSession(session_path=tmp_path / "s.json")
    sess.requests_session.cookies.set(
        "li_at",
        "AQEDAAAAAAAAAAAAAAAAAAA_long_value",
        domain=".linkedin.com",
    )
    sess.requests_session.cookies.set(
        "JSESSIONID",
        '"ajax:12345"',
        domain=".linkedin.com",
    )
    summary = sess.auth_summary()
    assert summary["has_li_at"] is True
    assert summary["has_jsessionid"] is True
    assert summary["li_at"] is not None
    assert "AQEDAAAAAAAAAAAAAAAAAAA_long_value" not in summary["li_at"]
    assert "…" in summary["li_at"]


def test_auth_headers_include_csrf_and_xli_track(tmp_path: Path) -> None:
    sess = LinkedInSession(session_path=tmp_path / "s.json")
    sess.requests_session.cookies.set(
        "JSESSIONID",
        '"ajax:hdr"',
        domain=".linkedin.com",
    )
    headers = sess.auth_headers()
    assert headers["csrf-token"] == "ajax:hdr"
    assert headers["User-Agent"] == DEFAULT_USER_AGENT
    assert "X-Li-Track" in headers
    payload = json.loads(headers["X-Li-Track"])
    assert payload["deviceFormFactor"] == "DESKTOP"
    assert isinstance(payload["displayWidth"], int)
    assert isinstance(payload["displayHeight"], int)


# ---------------------------------------------------------------------------
# X-Li-Track randomisation
# ---------------------------------------------------------------------------


def test_build_xli_track_header_respects_overrides() -> None:
    raw = build_xli_track_header(
        timezone_name="Europe/Berlin",
        display=(1920, 1080),
    )
    payload = json.loads(raw)
    assert payload["timezone"] == "Europe/Berlin"
    assert payload["displayWidth"] == 1920
    assert payload["displayHeight"] == 1080


def test_build_xli_track_header_uses_runtime_defaults() -> None:
    raw = build_xli_track_header()
    payload = json.loads(raw)
    assert payload["displayWidth"] > 0
    assert payload["displayHeight"] > 0
    assert payload["timezone"]


# ---------------------------------------------------------------------------
# Challenge detection (duck-typed response)
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, url: str, text: str = "", status_code: int = 200) -> None:
        self.url = url
        self.text = text
        self.status_code = status_code


def test_detect_challenge_on_checkpoint_response() -> None:
    resp = _FakeResponse(
        "https://www.linkedin.com/checkpoint/challenge/",
        status_code=302,
    )
    err = LinkedInSession.detect_challenge(resp)
    assert err is not None
    assert err.status == 302


def test_detect_challenge_clean_response() -> None:
    resp = _FakeResponse("https://www.linkedin.com/feed/", text="ok")
    assert LinkedInSession.detect_challenge(resp) is None


# ---------------------------------------------------------------------------
# login_interactive with a fully mocked Playwright
# ---------------------------------------------------------------------------


class _FakePage:
    def __init__(self) -> None:
        self.goto_calls: list[str] = []

    def goto(self, url: str) -> None:
        self.goto_calls.append(url)


class _FakeContext:
    def __init__(self, cookies: list[dict[str, Any]]) -> None:
        self._cookies = cookies

    def new_page(self) -> _FakePage:
        return _FakePage()

    def cookies(self) -> list[dict[str, Any]]:
        return self._cookies

    def storage_state(self, path: str | None = None) -> dict[str, Any]:
        return {"origins": []}


class _FakeBrowser:
    def __init__(self, cookies: list[dict[str, Any]]) -> None:
        self._cookies = cookies
        self.closed = False

    def new_context(self, user_agent: str | None = None) -> _FakeContext:
        return _FakeContext(self._cookies)

    def is_connected(self) -> bool:
        return not self.closed

    def close(self) -> None:
        self.closed = True


class _FakeBrowserType:
    def __init__(self, cookies: list[dict[str, Any]]) -> None:
        self._cookies = cookies

    def launch(self, **_: Any) -> _FakeBrowser:
        return _FakeBrowser(self._cookies)


class _FakePlaywright:
    def __init__(self, cookies: list[dict[str, Any]]) -> None:
        self.chromium = _FakeBrowserType(cookies)
        self.firefox = _FakeBrowserType(cookies)
        self.webkit = _FakeBrowserType(cookies)


class _FakeSyncPlaywright:
    def __init__(self, cookies: list[dict[str, Any]]) -> None:
        self._cookies = cookies

    def __call__(self) -> _FakeSyncPlaywright:
        return self

    def __enter__(self) -> _FakePlaywright:
        return _FakePlaywright(self._cookies)

    def __exit__(self, *exc: Any) -> None:
        return None


def test_login_interactive_captures_li_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cookies = [
        {"name": "li_at", "value": "from-browser", "domain": ".linkedin.com"},
        {"name": "JSESSIONID", "value": '"ajax:777"', "domain": ".linkedin.com"},
        {"name": "ignore_me", "value": "x", "domain": ".example.com"},
    ]
    fake_sp = _FakeSyncPlaywright(cookies)
    monkeypatch.setattr(
        LinkedInSession,
        "_import_playwright",
        staticmethod(lambda: fake_sp),
    )

    sess = LinkedInSession(session_path=tmp_path / "s.json")
    meta = sess.login_interactive(timeout_seconds=5)

    assert sess.cookie_value("li_at") == "from-browser"
    assert sess.cookie_value("JSESSIONID") == '"ajax:777"'
    assert sess.cookie_value("ignore_me") is None
    assert meta["source"] == "browser_import"
    assert meta["captured_count"] == 2


def test_login_interactive_times_out_when_no_li_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cookies: list[dict[str, Any]] = []
    fake_sp = _FakeSyncPlaywright(cookies)
    monkeypatch.setattr(
        LinkedInSession,
        "_import_playwright",
        staticmethod(lambda: fake_sp),
    )
    # Collapse the 1-second sleep loop so the test finishes instantly.
    monkeypatch.setattr("core.sources.linkedin.session.time.sleep", lambda _s: None)

    start = {"value": 1_000_000.0}

    def _fake_time() -> float:
        start["value"] += 2.0
        return start["value"]

    monkeypatch.setattr(session_mod.time, "time", _fake_time)

    sess = LinkedInSession(session_path=tmp_path / "s.json")
    with pytest.raises(LinkedInSessionError):
        sess.login_interactive(timeout_seconds=3)


def test_login_interactive_rejects_unknown_browser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        LinkedInSession,
        "_import_playwright",
        staticmethod(lambda: _FakeSyncPlaywright([])),
    )
    sess = LinkedInSession(session_path=tmp_path / "s.json")
    with pytest.raises(LinkedInSessionError):
        sess.login_interactive(browser_name="internet-explorer", timeout_seconds=5)
