"""Pre-LLM stoplist filters: title/company blacklists and persistent reject-list.

Loaded from ``config/settings.toml [filters]`` (shipped defaults) and
``config/rejected.json`` (runtime user-reject log, gitignored). All checks are
O(1) set lookups or single-pass substring scans — cheap enough to run before
any LLM call. See ADR-013 and ticket 321.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import os
from pathlib import Path
import re
import tempfile
from typing import Any

try:  # Python 3.11+: tomllib is stdlib.
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # pragma: no cover — 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]

logger = logging.getLogger(__name__)


def _coerce_str_list(raw: Any) -> list[str]:
    """Return ``raw`` as a list of non-empty strings (casefolded)."""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            value = item.strip().casefold()
            if value:
                out.append(value)
    return out


@dataclass(slots=True)
class Stoplists:
    """Title, company and persistent-reject stoplists.

    Attributes:
        title_blacklist: Lowercased substrings matched against job titles.
        company_blacklist: Lowercased exact-match set for normalized company
            names.
        rejected_ids: ``dedup_hash`` values the user has explicitly rejected;
            serialized in ``config/rejected.json``.
        reject_path: Path to the persistent reject log (for ``add_reject``).
    """

    title_blacklist: set[str] = field(default_factory=set)
    company_blacklist: set[str] = field(default_factory=set)
    rejected_ids: set[str] = field(default_factory=set)
    reject_path: Path = field(default_factory=lambda: Path("config/rejected.json"))

    @classmethod
    def load(
        cls,
        settings_path: str | os.PathLike[str] = "config/settings.toml",
        reject_path: str | os.PathLike[str] = "config/rejected.json",
    ) -> Stoplists:
        """Load stoplists from TOML settings + JSON reject log.

        Args:
            settings_path: Path to ``settings.toml`` — reads the ``[filters]``
                section (keys: ``title_blacklist``, ``company_blacklist``).
                Missing file or section yields empty defaults.
            reject_path: Path to ``rejected.json``. Missing file yields empty
                set; malformed JSON is logged and ignored.

        Returns:
            Populated ``Stoplists`` instance.
        """
        settings_p = Path(settings_path)
        reject_p = Path(reject_path)

        title_bl: set[str] = set()
        company_bl: set[str] = set()
        if settings_p.is_file():
            try:
                with settings_p.open("rb") as fh:
                    data = tomllib.load(fh)
                filters_section = data.get("filters", {}) or {}
                title_bl = set(_coerce_str_list(filters_section.get("title_blacklist")))
                company_bl = set(
                    _coerce_str_list(filters_section.get("company_blacklist")),
                )
            except tomllib.TOMLDecodeError as exc:
                # Malformed TOML is an operator error — escalate visibility so
                # it does not silently disable filtering across ingest cycles.
                logger.error(
                    "stoplists: MALFORMED TOML in %s (%s); filters DISABLED until fixed",
                    settings_p,
                    exc,
                    exc_info=True,
                )
            except OSError as exc:
                logger.warning(
                    "stoplists: failed to read %s: %s",
                    settings_p,
                    exc,
                )

        rejected: set[str] = set()
        if reject_p.is_file():
            try:
                with reject_p.open("r", encoding="utf-8") as fh:
                    payload = json.load(fh)
                if isinstance(payload, dict):
                    entries = payload.get("rejected")
                    if isinstance(entries, list):
                        rejected = {str(x) for x in entries if isinstance(x, str)}
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("stoplists: failed to read %s: %s", reject_p, exc)

        return cls(
            title_blacklist=title_bl,
            company_blacklist=company_bl,
            rejected_ids=rejected,
            reject_path=reject_p,
        )

    def is_title_blacklisted(self, title: str) -> bool:
        """Return True if any blacklisted phrase matches ``title`` as a whole
        word / phrase.

        Uses word-boundary regex matching instead of naive substring ``in``
        to avoid false positives where a short stopword is a prefix/suffix
        of a legitimate title token (e.g. ``"intern"`` must NOT match
        ``"Internal Tools Engineer"`` or ``"International Engineer"``).

        Multi-word blacklist entries (e.g. ``"qa engineer"``) are matched
        as a contiguous phrase with word boundaries on both ends, so
        ``"QA Engineer II"`` still matches but ``"QAEngineering Lead"``
        would not.
        """
        if not title:
            return False
        t = title.casefold()
        for bad in self.title_blacklist:
            if not bad:
                continue
            # Build a word-boundary pattern: ``\bintern\b`` hits "Intern"
            # and "intern - AI" but not "Internal Tools".
            pattern = r"\b" + re.escape(bad) + r"\b"
            if re.search(pattern, t):
                return True
        return False

    def is_company_blacklisted(self, company: str) -> bool:
        """Return True if the normalized company name is blacklisted."""
        return (company or "").casefold().strip() in self.company_blacklist

    def is_in_reject_list(self, dedup_hash: str) -> bool:
        """Return True if the given ``dedup_hash`` is in the user-reject log."""
        return bool(dedup_hash) and dedup_hash in self.rejected_ids

    @staticmethod
    def add_company(
        company: str,
        settings_path: str | os.PathLike[str] = "config/settings.toml",
    ) -> bool:
        """Atomically append ``company`` to ``[filters].company_blacklist``.

        Reads the existing TOML, casefolds + dedupes the company token, and
        writes the file back via tmp+rename. Returns ``True`` when the file
        was modified (new entry), ``False`` when the company was already on
        the list (noop).

        The change is picked up by the next ingest cycle because
        :meth:`Stoplists.load` re-reads settings.toml on every cycle —
        no restart required.
        """
        token = (company or "").casefold().strip()
        if not token:
            return False
        try:
            import tomli_w  # type: ignore[import-not-found]
        except ModuleNotFoundError as exc:  # pragma: no cover
            raise RuntimeError(
                "tomli_w is required to mutate settings.toml; "
                "add it to pyproject.toml dependencies.",
            ) from exc

        path = Path(settings_path)
        data: dict[str, Any] = {}
        if path.is_file():
            with path.open("rb") as fh:
                data = tomllib.load(fh)

        filters_section = data.setdefault("filters", {}) or {}
        existing = list(filters_section.get("company_blacklist") or [])
        existing_tokens = {
            str(x).casefold().strip() for x in existing if isinstance(x, str)
        }
        if token in existing_tokens:
            return False

        # Preserve casing of newly-added tokens so the file stays readable;
        # the loader casefolds on read so matching is case-insensitive.
        existing.append(company.strip())
        filters_section["company_blacklist"] = existing
        data["filters"] = filters_section

        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=path.name + ".",
            suffix=".tmp",
            dir=str(path.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                tomli_w.dump(data, fh)
                fh.flush()
                os.fsync(fh.fileno())
            tmp_path.replace(path)
        except OSError:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    logger.debug("stoplists: failed to clean temp %s", tmp_path)
            raise
        return True

    def add_reject(self, dedup_hash: str) -> None:
        """Append ``dedup_hash`` to the persistent reject log (atomic write).

        Writes to ``<reject_path>.tmp``, fsyncs, then renames over the target.
        The in-memory ``rejected_ids`` set is updated in lockstep.
        """
        if not dedup_hash:
            return
        if dedup_hash in self.rejected_ids:
            return

        self.rejected_ids.add(dedup_hash)
        self.reject_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"rejected": sorted(self.rejected_ids)}

        fd, tmp_name = tempfile.mkstemp(
            prefix=self.reject_path.name + ".",
            suffix=".tmp",
            dir=str(self.reject_path.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            tmp_path.replace(self.reject_path)
        except OSError:
            # Roll back the in-memory addition to keep state consistent.
            self.rejected_ids.discard(dedup_hash)
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    logger.debug("stoplists: failed to clean temp %s", tmp_path)
            raise
