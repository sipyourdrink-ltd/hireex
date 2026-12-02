"""
Utility helpers to obtain fresh LinkedIn session cookies via a real browser.

When the regular username/password flow triggers a captcha challenge, running the
browserless request approach fails.  This helper launches a **non-headless**
Chromium window using Playwright so that a human can solve the captcha and
complete the login step manually.  Once LinkedIn redirects to the feed the
resulting cookies are captured, converted into a `requests.cookies.RequestsCookieJar`
instance and optionally persisted via `CookieRepository` so that subsequent API
calls can reuse the session without another interactive login.

All UI-automation logic is encapsulated here to keep `client.py` free from heavy
browser dependencies.
"""

from __future__ import annotations

import logging
import re
import subprocess

from requests.cookies import RequestsCookieJar, create_cookie

logger = logging.getLogger(__name__)

# Prefer patchright (drop-in Playwright fork with fingerprint evasion — ADR-009).
# Fall back to stock playwright with a loud warning so ops notice.
try:
    from patchright.sync_api import (
        TimeoutError as PlaywrightTimeoutError,
        sync_playwright,
    )
except ModuleNotFoundError:  # pragma: no cover – optional dep
    try:
        from playwright.sync_api import (
            TimeoutError as PlaywrightTimeoutError,
            sync_playwright,
        )

        logger.warning(
            "patchright not installed; falling back to playwright "
            "— fingerprint protection disabled",
        )
    except ModuleNotFoundError as exc:
        raise ImportError(
            "Neither patchright nor playwright is installed.  Run "
            "'uv add patchright' (preferred) or 'pip install playwright && "
            "playwright install'.",
        ) from exc

# Local import – kept here to avoid circular deps at import-time
from .cookie_repository import CookieRepository  # pylint: disable=wrong-import-position

_LINKEDIN_LOGIN_URL = "https://www.linkedin.com/login"
_FEED_URL_PATTERN = re.compile(r"linkedin\.com/(feed|notifications|mwlite).*", re.I)


def _to_cookie_jar(cookies: list[dict]) -> RequestsCookieJar:
    """Convert a list of Playwright cookies to a RequestsCookieJar."""
    jar = RequestsCookieJar()
    for c in cookies:
        jar.set_cookie(
            create_cookie(
                name=c["name"],
                value=c["value"],
                domain=c.get("domain", "linkedin.com"),
                path=c.get("path", "/"),
                expires=c.get("expires"),
                secure=c.get("secure", False),
                rest={"HttpOnly": c.get("httpOnly", False)},
            ),
        )
    return jar


def fetch_cookies_playwright(
    username: str,
    password: str,
    *,
    cookies_dir: str = "",  # repository path – follows Client default
    browser_timeout_ms: int = 180_000,
) -> RequestsCookieJar:
    """Launch an interactive Chromium window and return fresh session cookies.

    Args:
        username: LinkedIn login (email).
        password: LinkedIn password.
        cookies_dir: Directory where cookie repository stores sessions.
        browser_timeout_ms: Max time to wait for successful login before falling
            back to manual prompt.

    Returns:
        A populated `RequestsCookieJar` ready to be injected into *Client*.
    """

    logger.info("Starting interactive Playwright login to fetch cookies…")

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=False)
        except Exception:  # pragma: no cover – install fallback
            logger.warning(
                "Playwright browsers seem missing. Attempting automatic installation…",
            )
            try:
                subprocess.run(["playwright", "install", "chromium"], check=True)
            except Exception as install_err:
                raise RuntimeError(
                    "Failed to install Playwright browsers automatically. "
                    "Run 'playwright install' manually and retry.",
                ) from install_err

            browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(_LINKEDIN_LOGIN_URL, wait_until="domcontentloaded")

        # Autofill credentials – user can still edit before submitting
        page.fill("input#username", username, timeout=10_000)
        page.fill("input#password", password, timeout=10_000)
        page.click("button[type=submit]", timeout=10_000)

        # Wait for redirect to the feed (or similar) –  user may need to solve captcha
        try:
            page.wait_for_url(_FEED_URL_PATTERN, timeout=browser_timeout_ms)
        except PlaywrightTimeoutError:
            logger.warning(
                "Timed out waiting for automatic login.  You likely need to solve "
                "a captcha in the opened browser.  Complete any challenge, then "
                "press ENTER here to continue.",
            )
            input()  # allow manual confirmation

        # Capture cookies from the logged-in context
        cookies = context.cookies()
        browser.close()

    jar = _to_cookie_jar(cookies)

    # Persist for future non-interactive sessions
    try:
        CookieRepository(cookies_dir=cookies_dir).save(jar, username)
    except Exception as exc:  # pragma: no cover – best-effort persistence
        logger.warning("Failed to persist cookies – %s", exc, exc_info=exc)

    logger.info("Successfully captured %d cookies via Playwright", len(jar))
    return jar
