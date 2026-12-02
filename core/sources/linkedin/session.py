# Portions ported from github.com/codyrobertson/linkedin-cli (MIT).
# File >400 LOC is intentional: the auth/cookie/CSRF/challenge machinery is
# the single-source-of-truth for LinkedIn session state (see ADR-008) and
# the ticket explicitly ports the upstream ~400 LOC as one cohesive unit.
"""LinkedIn session management — cookies, CSRF, interactive browser login.

Provides :class:`LinkedInSession`, the single owner of LinkedIn auth state:

- Loads / saves the cookie jar to ``config/linkedin_session.json`` (mode 0o600).
- Derives the ``csrf-token`` header from the ``JSESSIONID`` cookie.
- Detects LinkedIn authentication challenges (checkpoint / authwall / unusual
  activity) on a response and raises :class:`LinkedInChallengeError`.
- Runs an interactive ``patchright`` (fallback: ``playwright``) browser login
  loop that polls ``context.cookies()`` until ``li_at`` appears.
- Emits an ``X-Li-Track`` fingerprint header with runtime timezone + a
  whitelisted display size instead of the hard-coded Phoenix / 3440x1440
  values used by the upstream ``linkedin-cli`` sources (mining report
  ``cloned/_reports/linkedin-cli.md`` §11 flags those as a cross-user
  pattern-match risk).

The class is intentionally dependency-light so that ``tests/unit`` can exercise
it without real Playwright / HTTP traffic — only ``requests`` is imported and
the Playwright integration lives behind ``import patchright`` guarded inside
:meth:`login_interactive`.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import logging
from pathlib import Path
import random
import time
from typing import Any

import requests
from requests import Session
from requests.cookies import RequestsCookieJar, cookiejar_from_dict
from requests.utils import dict_from_cookiejar

from core.sources.linkedin.challenges import (
    LinkedInChallengeError,
    detect_challenge_from_url_or_body,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_USER_AGENT: str = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)
DEFAULT_SESSION_PATH: Path = Path("config/linkedin_session.json")
DEFAULT_TIMEOUT: int = 30

# Small whitelist of plausible desktop display sizes — chosen instead of the
# hardcoded 3440x1440 used upstream (mining report §11).
_DISPLAY_WHITELIST: tuple[tuple[int, int], ...] = (
    (1920, 1080),
    (2560, 1440),
    (1680, 1050),
    (1440, 900),
    (1366, 768),
)


class LinkedInSessionError(RuntimeError):
    """Raised when LinkedIn session state is missing, stale or corrupted."""


# ---------------------------------------------------------------------------
# Small helpers (module-level so tests can hit them without building a Session)
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _masked(value: str | None, keep: int = 4) -> str | None:
    if not value:
        return None
    if len(value) <= keep * 2:
        return "*" * len(value)
    return value[:keep] + "…" + value[-keep:]


def build_requests_session(user_agent: str | None = None) -> Session:
    """Construct a baseline ``requests.Session`` with the usual LinkedIn headers."""
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": user_agent or DEFAULT_USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        },
    )
    return session


def csrf_from_jsessionid(jsessionid: str | None) -> str | None:
    """Return the ``csrf-token`` header value derived from ``JSESSIONID``.

    LinkedIn's ``JSESSIONID`` cookie is wrapped in double quotes; the CSRF
    header is the unquoted value.
    """
    if not jsessionid:
        return None
    return jsessionid.strip('"')


def build_xli_track_header(
    *,
    timezone_name: str | None = None,
    display: tuple[int, int] | None = None,
) -> str:
    """Build an ``X-Li-Track`` header with runtime timezone + whitelisted display.

    Upstream ``linkedin-cli`` hard-codes ``America/Phoenix`` + ``3440x1440``
    which makes it trivial to fingerprint requests across users.  We default to
    the host's ``time.tzname`` and pick a display size from a small desktop
    whitelist.

    Args:
        timezone_name: Override timezone.  Defaults to ``time.tzname[0]``
            (falling back to ``"UTC"``).
        display: ``(width, height)``.  Defaults to a randomly-chosen entry from
            the whitelist.

    Returns:
        JSON-encoded string suitable for ``headers["X-Li-Track"] = ...``.
    """
    if timezone_name is None:
        timezone_name = (time.tzname[0] if time.tzname else "UTC") or "UTC"
    if display is None:
        display = random.choice(_DISPLAY_WHITELIST)
    width, height = display
    # `timezoneOffset` is hours east of UTC; LinkedIn accepts integers.
    offset_seconds = -time.timezone if time.daylight == 0 else -time.altzone
    offset_hours = int(offset_seconds // 3600)
    payload: dict[str, Any] = {
        "clientVersion": "1.13.42872",
        "mpVersion": "1.13.42872",
        "osName": "web",
        "timezoneOffset": offset_hours,
        "timezone": timezone_name,
        "deviceFormFactor": "DESKTOP",
        "mpName": "voyager-web",
        "displayDensity": 1,
        "displayWidth": width,
        "displayHeight": height,
    }
    return json.dumps(payload, separators=(",", ":"))


def _resolve_session_path(explicit: Path | str | None = None) -> Path:
    """Resolve the on-disk cookie path.

    Precedence: explicit argument → ``settings.linkedin.session_path`` if
    present → :data:`DEFAULT_SESSION_PATH`.  Settings loading is wrapped in a
    try/except so tests can import the module without configuring anything.
    """
    if explicit is not None:
        return Path(explicit)
    try:
        # Lazy import: tests import this module without a populated settings tree.
        from core.config import _default_user_id, get_settings_for_user

        # MT-03: ``linkedin.session_path`` is per-user via the settings
        # loader. ``_default_user_id`` covers boot-time / CLI calls that
        # have no user context yet.
        settings = get_settings_for_user(_default_user_id())
        candidate = getattr(settings, "linkedin", None)
        if candidate is not None:
            raw_path = getattr(candidate, "session_path", None)
            if raw_path:
                return Path(raw_path)
    except Exception as exc:  # pragma: no cover - settings are optional here
        logger.debug("Could not read settings.linkedin.session_path: %s", exc)
    return DEFAULT_SESSION_PATH


# ---------------------------------------------------------------------------
# LinkedInSession
# ---------------------------------------------------------------------------


class LinkedInSession:
    """Owner of cookie jar, CSRF token and interactive-login machinery.

    Example:
        >>> sess = LinkedInSession()
        >>> sess.load()                   # doctest: +SKIP
        >>> if not sess.is_authenticated():
        ...     sess.login_interactive()  # doctest: +SKIP
        >>> headers = sess.auth_headers()
    """

    def __init__(
        self,
        *,
        session_path: Path | str | None = None,
        user_agent: str | None = None,
    ) -> None:
        self.session_path: Path = _resolve_session_path(session_path)
        self.user_agent: str = user_agent or DEFAULT_USER_AGENT
        self._requests_session: Session = build_requests_session(self.user_agent)
        self._meta: dict[str, Any] = {}

    # -- cookie helpers ----------------------------------------------------

    @property
    def cookies(self) -> RequestsCookieJar:
        return self._requests_session.cookies  # type: ignore[return-value]

    @cookies.setter
    def cookies(self, jar: RequestsCookieJar) -> None:
        self._requests_session.cookies = jar  # type: ignore[assignment]

    @property
    def requests_session(self) -> Session:
        """Underlying ``requests.Session`` — handy for incremental adoption."""
        return self._requests_session

    def cookie_value(self, name: str) -> str | None:
        for cookie in self._requests_session.cookies:
            if cookie.name == name:
                return cookie.value
        return None

    # -- persistence -------------------------------------------------------

    def _ensure_parent_dir(self) -> None:
        parent = self.session_path.parent
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            parent.chmod(0o700)
        except OSError as exc:
            logger.debug("chmod 0o700 on %s skipped: %s", parent, exc)

    def save(self, meta: dict[str, Any] | None = None) -> None:
        """Persist cookies + meta to :attr:`session_path` with owner-only perms."""
        self._ensure_parent_dir()
        payload = {
            "saved_at": _now_iso(),
            "cookies": dict_from_cookiejar(self._requests_session.cookies),
            "meta": {**self._meta, **(meta or {})},
        }
        self.session_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        try:
            self.session_path.chmod(0o600)
        except OSError as exc:
            logger.warning(
                "Failed to chmod 0o600 on %s: %s — cookie file may be world-readable",
                self.session_path,
                exc,
            )
        logger.info(
            "Saved LinkedIn session to %s (cookies=%d)",
            self.session_path,
            len(payload["cookies"]),
        )

    def load(self, *, required: bool = False) -> bool:
        """Load cookies from disk.

        Args:
            required: if ``True``, raise :class:`LinkedInSessionError` when the
                cookie file is missing.  Defaults to ``False`` — callers are
                expected to fall through to :meth:`login_interactive`.

        Returns:
            ``True`` if cookies were loaded, ``False`` otherwise.
        """
        if not self.session_path.exists():
            if required:
                raise LinkedInSessionError(
                    f"No saved LinkedIn session at {self.session_path}. "
                    "Run login_interactive() first.",
                )
            return False
        try:
            data = json.loads(self.session_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LinkedInSessionError(
                f"Failed to read session file {self.session_path}: {exc}",
            ) from exc
        self._meta = data.get("meta") or {}
        ua = self._meta.get("user_agent") or self.user_agent
        self._requests_session = build_requests_session(ua)
        self._requests_session.cookies = cookiejar_from_dict(data.get("cookies") or {})
        return True

    # -- CSRF / auth summary ----------------------------------------------

    def refresh_csrf(self) -> str | None:
        """Return the current CSRF token (derived from ``JSESSIONID``).

        This is a pure read — the cookie jar itself is the source of truth.
        The method name matches the ticket's API expectation.
        """
        return csrf_from_jsessionid(self.cookie_value("JSESSIONID"))

    def is_authenticated(self) -> bool:
        """Heuristic: session is usable if ``li_at`` cookie is present."""
        return bool(self.cookie_value("li_at"))

    def auth_summary(self) -> dict[str, Any]:
        """Return a log-safe summary of the current auth state."""
        li_at = self.cookie_value("li_at")
        jsessionid = self.cookie_value("JSESSIONID")
        return {
            "has_li_at": bool(li_at),
            "li_at": _masked(li_at),
            "has_jsessionid": bool(jsessionid),
            "jsessionid": _masked(jsessionid),
            "csrf_token": _masked(self.refresh_csrf()),
            "session_path": str(self.session_path),
        }

    def auth_headers(self) -> dict[str, str]:
        """Return the headers every authenticated Voyager call needs."""
        headers: dict[str, str] = {
            "User-Agent": self.user_agent,
            "Accept-Language": "en-US,en;q=0.9",
            "X-Li-Lang": "en_US",
            "X-Li-Track": build_xli_track_header(),
        }
        csrf = self.refresh_csrf()
        if csrf:
            headers["csrf-token"] = csrf
        return headers

    # -- challenge detection ----------------------------------------------

    @staticmethod
    def detect_challenge(response: Any) -> LinkedInChallengeError | None:
        """Inspect a response for LinkedIn auth-challenge markers.

        Accepts anything duck-typed like ``requests.Response`` (needs ``url``,
        ``text`` and ``status_code``) so the same helper works with httpx /
        patchright responses in the future.

        Returns:
            A :class:`LinkedInChallengeError` ready to raise, or ``None``.
        """
        url = getattr(response, "url", "") or ""
        body = getattr(response, "text", None)
        status = int(getattr(response, "status_code", 0) or 0)
        return detect_challenge_from_url_or_body(str(url), body, status)

    # -- interactive login -------------------------------------------------

    def login_interactive(
        self,
        *,
        browser_name: str = "chromium",
        timeout_seconds: int = 300,
        storage_state_path: Path | str | None = None,
    ) -> dict[str, Any]:
        """Launch a non-headless browser and capture cookies once ``li_at`` appears.

        Prefers ``patchright`` (drop-in Playwright fork with fingerprint
        evasion — ADR-009) and falls back to stock ``playwright`` with a loud
        warning when it is not installed.

        Args:
            browser_name: ``"chromium"`` / ``"chrome"`` / ``"firefox"``.
            timeout_seconds: Max seconds to wait for ``li_at``.
            storage_state_path: Optional path to dump Playwright storage state
                (handy for debugging; never written automatically).

        Returns:
            Meta dict with ``source``, ``browser_name``, ``captured_count``.

        Raises:
            LinkedInSessionError: timeout, browser closed early, launcher missing.
        """
        sync_playwright = self._import_playwright()

        key = self._browser_key(browser_name)
        if timeout_seconds <= 0:
            raise LinkedInSessionError("timeout_seconds must be positive")

        launch_kwargs: dict[str, Any] = {
            "headless": False,
            "timeout": timeout_seconds * 1000,
        }

        logger.info(
            "Launching %s for LinkedIn interactive login (timeout=%ds)",
            browser_name,
            timeout_seconds,
        )

        with sync_playwright() as playwright:
            browser_type = getattr(playwright, key, None)
            if browser_type is None:
                raise LinkedInSessionError(f"Unsupported browser launcher: {key}")
            try:
                browser = browser_type.launch(**launch_kwargs)
            except Exception as exc:
                raise LinkedInSessionError(
                    f"Failed to launch {browser_name}: {exc}",
                ) from exc

            context = browser.new_context(user_agent=self.user_agent)
            page = context.new_page()
            page.goto("https://www.linkedin.com/feed/")

            deadline = time.time() + timeout_seconds
            while time.time() < deadline:
                is_connected = getattr(browser, "is_connected", None)
                if callable(is_connected) and not is_connected():
                    raise LinkedInSessionError(
                        "Browser closed before LinkedIn login completed",
                    )
                cookies = context.cookies()
                cookie_map = self._filter_linkedin_cookies(cookies)
                if cookie_map.get("li_at"):
                    self._requests_session = build_requests_session(self.user_agent)
                    self._requests_session.cookies = cookiejar_from_dict(cookie_map)
                    if not self.refresh_csrf():
                        # Preserve JSESSIONID placeholder if present
                        self._requests_session.cookies.set(
                            "JSESSIONID",
                            cookie_map.get("JSESSIONID", ""),
                        )
                    storage_state: dict[str, Any] | None = None
                    if storage_state_path:
                        try:
                            context.storage_state(path=str(storage_state_path))
                        except Exception as exc:  # pragma: no cover - debug only
                            logger.debug("storage_state dump failed: %s", exc)
                    try:
                        storage_state = context.storage_state()
                    except Exception:  # pragma: no cover - best effort
                        storage_state = None
                    browser.close()
                    meta = {
                        "source": "browser_import",
                        "browser_name": browser_name,
                        "captured_count": len(cookie_map),
                        "captured_at": _now_iso(),
                        "storage_origins": (storage_state or {}).get("origins", []),
                        "user_agent": self.user_agent,
                    }
                    self._meta.update(meta)
                    return meta
                time.sleep(1)

            browser.close()

        raise LinkedInSessionError(
            f"Timed out after {timeout_seconds}s waiting for LinkedIn login",
        )

    # -- private helpers ---------------------------------------------------

    @staticmethod
    def _browser_key(browser_name: str) -> str:
        name = browser_name.strip().lower()
        if name in {"chrome", "chromium", "brave"}:
            return "chromium"
        if name == "firefox":
            return "firefox"
        if name == "webkit":
            return "webkit"
        raise LinkedInSessionError(f"Unsupported browser: {browser_name}")

    @staticmethod
    def _filter_linkedin_cookies(
        browser_cookies: list[dict[str, Any]],
    ) -> dict[str, str]:
        out: dict[str, str] = {}
        for cookie in browser_cookies:
            name = cookie.get("name")
            value = cookie.get("value")
            domain = cookie.get("domain", "")
            if not isinstance(name, str) or not isinstance(value, str):
                continue
            if "linkedin.com" not in domain:
                continue
            out[name] = value
        return out

    @staticmethod
    def _import_playwright() -> Any:
        """Return a ``sync_playwright`` callable from patchright, or playwright.

        Patchright is a drop-in Playwright fork with built-in fingerprint
        evasion (ADR-009).  We prefer it and fall back loudly so ops notices
        the missing fingerprint protection.

        Nested imports and return-in-try are deliberate: the whole point is to
        attempt the patchright import, then fall back to stock playwright.
        """
        try:
            from patchright.sync_api import sync_playwright as _sp

            logger.debug("Using patchright.sync_api.sync_playwright")
            return _sp  # noqa: TRY300
        except ImportError:
            pass

        try:
            from playwright.sync_api import sync_playwright as _sp_pw

            logger.warning(
                "patchright not installed; falling back to playwright "
                "— fingerprint protection disabled",
            )
            return _sp_pw  # noqa: TRY300
        except ImportError as exc:
            raise LinkedInSessionError(
                "Neither patchright nor playwright is installed. "
                "Run `uv add patchright` (preferred) or "
                "`pip install playwright && playwright install`.",
            ) from exc


__all__ = [
    "DEFAULT_SESSION_PATH",
    "DEFAULT_USER_AGENT",
    "LinkedInSession",
    "LinkedInSessionError",
    "build_requests_session",
    "build_xli_track_header",
    "csrf_from_jsessionid",
]
