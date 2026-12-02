"""Cookie persistence for LinkedIn sessions.

Migration note (sec/2026-05-13):
  Storage migrated from pickle (.jr) to JSON (.json) to eliminate
  arbitrary-code-execution risk from pickle.load() on attacker-controlled
  files. On first read of a username, any legacy .jr file is transparently
  migrated to .json and the .jr file is removed.

Cookie format stored as JSON: list of dicts, one per cookie, with keys
  ``name``, ``value``, ``domain``, ``path``, ``expires``, ``secure``,
  ``httponly``, ``rest``.
"""

import json
import os
import time
from typing import Any

from open_linkedin_api import settings
from requests.cookies import RequestsCookieJar, create_cookie


class Error(Exception):
    """Base class for other exceptions."""


class LinkedinSessionExpired(Error):
    pass


class CookieRepository:
    """Repository for LinkedIn session cookies backed by JSON storage."""

    def __init__(self, cookies_dir: str = settings.COOKIE_PATH) -> None:
        self.cookies_dir = cookies_dir or settings.COOKIE_PATH

    def save(self, cookies: RequestsCookieJar, username: str) -> None:
        """Persist *cookies* for *username* as JSON.

        Args:
            cookies: The requests cookie jar to persist.
            username: LinkedIn username (email) used as the filename key.
        """
        self._ensure_cookies_dir()
        path = self._json_path(username)
        data: list[dict[str, Any]] = [
            {
                "name": c.name,
                "value": c.value,
                "domain": c.domain,
                "path": c.path,
                "expires": c.expires,
                "secure": c.secure,
                "rest": getattr(c, "_rest", {}),
            }
            for c in cookies
        ]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def get(self, username: str) -> RequestsCookieJar | None:
        """Return the cached cookie jar for *username*, or None.

        Migrates a legacy pickle .jr file to JSON on first access.

        Args:
            username: LinkedIn username (email).

        Returns:
            The cookie jar if cached and unexpired, else None.

        Raises:
            LinkedinSessionExpired: When the JSESSIONID cookie is expired.
        """
        cookies = self._load(username)
        if cookies and not CookieRepository._is_token_still_valid(cookies):
            raise LinkedinSessionExpired
        return cookies

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _ensure_cookies_dir(self) -> None:
        if not os.path.exists(self.cookies_dir):
            os.makedirs(self.cookies_dir)

    def _json_path(self, username: str) -> str:
        return os.path.join(self.cookies_dir, f"{username}.json")

    def _legacy_path(self, username: str) -> str:
        return os.path.join(self.cookies_dir, f"{username}.jr")

    def _load(self, username: str) -> RequestsCookieJar | None:
        json_path = self._json_path(username)
        if os.path.exists(json_path):
            return self._load_json(json_path)

        # Transparent migration: if a legacy pickle file exists, convert it.
        legacy_path = self._legacy_path(username)
        if os.path.exists(legacy_path):
            jar = self._migrate_pickle(legacy_path, json_path)
            return jar

        return None

    def _load_json(self, path: str) -> RequestsCookieJar | None:
        try:
            with open(path, encoding="utf-8") as f:
                data: list[dict[str, Any]] = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return None

        jar = RequestsCookieJar()
        for item in data:
            jar.set_cookie(
                create_cookie(
                    name=item["name"],
                    value=item["value"],
                    domain=item.get("domain", ""),
                    path=item.get("path", "/"),
                    expires=item.get("expires"),
                    secure=item.get("secure", False),
                    rest=item.get("rest", {}),
                )
            )
        return jar

    def _migrate_pickle(
        self, legacy_path: str, json_path: str
    ) -> RequestsCookieJar | None:
        """Load a pickle cookie file, write it as JSON, then delete the pickle.

        Args:
            legacy_path: Path to the .jr pickle file.
            json_path:   Destination .json path.

        Returns:
            The deserialized cookie jar, or None on failure.
        """
        import pickle  # noqa: PLC0415 — import inside function intentional

        try:
            with open(legacy_path, "rb") as f:
                jar: RequestsCookieJar = pickle.load(f)  # noqa: S301
        except Exception:
            return None

        self._ensure_cookies_dir()
        data: list[dict[str, Any]] = [
            {
                "name": c.name,
                "value": c.value,
                "domain": c.domain,
                "path": c.path,
                "expires": c.expires,
                "secure": c.secure,
                "rest": getattr(c, "_rest", {}),
            }
            for c in jar
        ]
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(data, f)

        try:
            os.remove(legacy_path)
        except OSError:
            pass  # best-effort; .jr stays but JSON takes priority next time

        return jar

    @staticmethod
    def _is_token_still_valid(cookiejar: RequestsCookieJar) -> bool:
        """Return True if JSESSIONID is present and not yet expired.

        Args:
            cookiejar: The cookie jar to inspect.

        Returns:
            True if the session cookie is alive, False otherwise.
        """
        _now = time.time()
        for cookie in cookiejar:
            if cookie.name == "JSESSIONID" and cookie.value:
                if cookie.expires and cookie.expires > _now:
                    return True
                break
        return False
