"""Resumable ingest checkpoint.

Persists a set of ``(query, location, filters_hash)`` combinations already
scraped in the current ingest cycle. On restart, combinations already marked
done are skipped so a crashed or killed run does not rescrape from scratch.

The checkpoint is per-user (MT-256) to avoid cross-tenant "done" leaks
in fan-out / multi-tenant ingest cycles. Pre-MT-256 it was a single
global file ``.hireex/checkpoint.json``; tenant A's "done" mark there
silently shortcut tenant B's identical-query ingest, losing tenant B's
``dropped_user_reject`` chance to influence the corpus. The file path
now resolves to ``.hireex/checkpoints/<user_slug>.json`` when a
``user_id`` is provided; the legacy global path stays for back-compat
single-tenant runs (e.g. CLI ``python __main__.py ingest`` with no
``--user-id``).

The checkpoint is NOT persistent across full ingest cycles — it is a
mid-cycle resume aid. A completed full pass should call :meth:`reset` so
the next cycle starts clean.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

CHECKPOINT_DIR = Path(".hireex")
CHECKPOINT_PATH = CHECKPOINT_DIR / "checkpoint.json"
PER_USER_DIR = CHECKPOINT_DIR / "checkpoints"

# Treat the checkpoint as stale if the file has not been touched in this many
# seconds — a crashed or SIGTERM'd cycle otherwise leaves the file fully
# populated and every combo short-circuits via ``is_done()`` forever. Must be
# a small multiple of the supervisor restart interval (default 1800 s) so a
# legitimate mid-cycle restart still resumes. Override with
# ``HIREEX_CHECKPOINT_TTL_SEC``. MT-117 dropped the default from 90m to 30m
# so even an accidentally-locked combo recovers within one supervisor cycle.
_DEFAULT_TTL_SEC = 30 * 60

# Per-user filename slug rules: lowercase alphanumeric + ``._-``; everything
# else folds into ``_``. Caps the slug length so a runaway email never
# produces a 250-byte filename. Hash-suffix preserves uniqueness when the
# slug collapses two distinct emails into the same skeleton (e.g. unicode).
_SLUG_PATTERN = re.compile(r"[^a-z0-9._-]+")
_MAX_SLUG_LEN = 64

_logger = logging.getLogger(__name__)


def _ttl_seconds() -> int:
    raw = os.environ.get("HIREEX_CHECKPOINT_TTL_SEC", "").strip()
    if not raw:
        return _DEFAULT_TTL_SEC
    try:
        v = int(raw)
    except ValueError:
        return _DEFAULT_TTL_SEC
    return max(60, v)


def _combo_key(query: str, location: str, filters: dict[str, Any]) -> str:
    """Return a short, stable hash for a ``(query, location, filters)`` combo.

    Uses ``sort_keys=True`` so dict ordering does not change the key. Location
    is normalised to an empty string when ``None`` so callers may pass either.
    """
    s = json.dumps(
        {"q": query, "loc": location or "", "f": filters or {}},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def _slug_for_user(user_id: str) -> str:
    """Turn ``user_id`` into a filesystem-safe slug.

    Email-shaped IDs land as ``alex_at_example.com``; UUIDs pass through
    verbatim (already filesystem-safe). The 8-char SHA256 suffix keeps
    distinct unicode emails apart even when their ASCII slug collapses.
    """
    raw = (user_id or "").strip().lower()
    skeleton = _SLUG_PATTERN.sub("_", raw)[:_MAX_SLUG_LEN].strip("._-")
    if not skeleton:
        skeleton = "user"
    suffix = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{skeleton}-{suffix}"


def _path_for_user(user_id: str | None) -> Path:
    """Resolve the checkpoint path for ``user_id`` (or the legacy global)."""
    if not user_id:
        return CHECKPOINT_PATH
    return PER_USER_DIR / f"{_slug_for_user(user_id)}.json"


class IngestCheckpoint:
    """File-backed set of already-scraped ingest combinations.

    The on-disk format is a JSON object ``{"done": [hash, ...]}``. Writes are
    atomic (tempfile + ``os.replace``) so a crash mid-write cannot corrupt the
    file.

    MT-256: pass ``user_id`` to scope the checkpoint to the owning user;
    omit it for the legacy single-tenant path.
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        user_id: str | None = None,
    ) -> None:
        # ``path`` wins when explicitly supplied (test paths) so the
        # MT-256 per-user resolution does not break fixtures that rely
        # on the override. Otherwise the path is computed from the
        # user_id and falls back to the legacy global file.
        self.path = path if path is not None else _path_for_user(user_id)
        self.user_id = user_id
        self.done: set[str] = set()

    def load(self) -> IngestCheckpoint:
        """Populate ``self.done`` from disk; return self for chaining.

        Files older than ``HIREEX_CHECKPOINT_TTL_SEC`` (default 30 min) are
        treated as stale — left behind by a crashed or killed cycle — and
        auto-reset so the next run does not infinitely short-circuit via
        ``is_done()``.
        """
        if self.path.exists():
            ttl = _ttl_seconds()
            with contextlib.suppress(OSError):
                age = time.time() - self.path.stat().st_mtime
                if age > ttl:
                    _logger.info(
                        "checkpoint stale (age=%.0fs > ttl=%ds); resetting",
                        age,
                        ttl,
                    )
                    self.reset()
                    return self
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                # Corrupt or unreadable checkpoint: treat as empty rather
                # than blocking ingest. The next successful mark_done will
                # overwrite it atomically.
                self.done = set()
                return self
            raw = data.get("done", []) if isinstance(data, dict) else []
            # Only a list can carry completion markers. Iterating a damaged
            # object would silently treat its keys as completed queries.
            if not isinstance(raw, list):
                raw = []
            self.done = {key for key in raw if isinstance(key, str)}
        return self

    def is_done(
        self,
        query: str,
        location: str,
        filters: dict[str, Any],
    ) -> bool:
        """Return True if this combination was already marked done."""
        return _combo_key(query, location, filters) in self.done

    def mark_done(
        self,
        query: str,
        location: str,
        filters: dict[str, Any],
    ) -> None:
        """Record that a combination has been successfully scraped."""
        pending = self.done | {_combo_key(query, location, filters)}
        self._atomic_write(pending)
        self.done = pending

    def reset(self) -> None:
        """Clear the in-memory set and remove the checkpoint file."""
        self.done.clear()
        if self.path.exists():
            # Raced with another resetter — fine.
            with contextlib.suppress(FileNotFoundError):
                self.path.unlink()

    def _atomic_write(self, pending: set[str]) -> None:
        """Publish a complete snapshot using a separate file for each writer."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.path.parent, delete_on_close=False
        ) as tmp:
            json.dump({"done": sorted(pending)}, tmp, indent=2)
            # Close before replacement on Windows. The context cleans up on failure.
            tmp.close()
            Path(tmp.name).replace(self.path)
