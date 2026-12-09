"""Migrate the legacy global TOMLs into per-user paths (MT-03).

The MT-03 loaders read ``config/profiles/<email>.toml``,
``config/queries/<email>.toml`` and ``config/user_settings/<email>.toml``,
falling back to the global TOMLs when the per-user file is absent. This
one-shot script seeds the admin's per-user files from the global TOMLs so
the upcoming MT-06 editor has something to edit.

Idempotency:

* Each (src, dst) pair is skipped when ``dst`` already exists. The script
  never overwrites a user-edited file.
* The global TOMLs are *not* deleted — they remain as the fallback for
  every user without a per-user file (and for tests / fresh checkouts).
* Re-running the script is therefore safe and emits ``skip: already
  exists`` for every target on the second pass.

Usage::

    uv run python scripts/migrate_global_to_user_configs.py
    uv run python scripts/migrate_global_to_user_configs.py --dry-run
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import shutil
import sys
import tomllib

# Make ``core.*`` importable when this file runs as a top-level script
# (``python scripts/migrate_global_to_user_configs.py`` from the repo root).
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from core.config import AuthSettings, _slugify_user_email  # noqa: E402
from core.profile.traits import sanitize_profile_toml  # noqa: E402

log = logging.getLogger("mt03.migrate")


# (global_toml, user_subdir, surface_label) — surface_label is purely for log
# readability so an operator can correlate "skip: profile already exists"
# with the loader code.
_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("candidate_profile.toml", "profiles", "profile"),
    ("search_queries.toml", "queries", "queries"),
    ("settings.toml", "user_settings", "settings"),
)


def _config_dir() -> Path:
    """Return the repo-rooted ``config/`` directory."""
    return _REPO_ROOT / "config"


def _migrate_one(
    *,
    src: Path,
    dst: Path,
    surface: str,
    dry_run: bool,
) -> str:
    """Copy ``src`` to ``dst`` if ``dst`` is missing.

    Returns:
        Status string: ``"skip"`` when ``dst`` already exists,
        ``"copy"`` when it was just created, ``"missing-src"`` when the
        source TOML is absent (e.g. a fresh checkout where the legacy
        global file was never populated), ``"invalid-src"`` when the
        profile source does not parse as TOML.
    """
    if dst.exists():
        log.info("skip: %s already exists (%s)", dst, surface)
        return "skip"
    if not src.exists():
        log.warning(
            "skip: %s missing — cannot seed %s for %s",
            src,
            dst,
            surface,
        )
        return "missing-src"
    if dry_run:
        log.info("dry-run: would copy %s -> %s (%s)", src, dst, surface)
        return "copy"
    if surface == "profile":
        # Psychological / health trait sections never reach a per-user
        # profile: the copy goes through the shared sanitiser.
        try:
            text = sanitize_profile_toml(src.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            log.warning("skip: %s is not valid TOML (%s): %s", src, surface, exc)
            return "invalid-src"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text, encoding="utf-8")
        log.info("copied %s -> %s (%s, sanitised)", src, dst, surface)
        return "copy"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    log.info("copied %s -> %s (%s)", src, dst, surface)
    return "copy"


def main(argv: list[str] | None = None) -> int:
    """Entry point. Returns 0 on success in every code path."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log the planned copies without touching disk.",
    )
    parser.add_argument(
        "--user",
        default=None,
        help=(
            "Override the target user email. Defaults to "
            "Settings.auth.default_user "
            "(``HIREEX_AUTH__DEFAULT_USER`` env var)."
        ),
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="Python logging level (DEBUG / INFO / WARNING / ERROR).",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(levelname)s %(name)s %(message)s",
    )

    admin_email = args.user or AuthSettings().default_user
    try:
        slug = _slugify_user_email(admin_email)
    except ValueError as exc:
        log.exception("invalid --user %r: %s", admin_email, exc)
        return 2

    cfg_dir = _config_dir()
    log.info(
        "MT-03 migration: target_user=%s slug=%s config_dir=%s dry_run=%s",
        admin_email,
        slug,
        cfg_dir,
        args.dry_run,
    )

    summary: dict[str, int] = {
        "skip": 0,
        "copy": 0,
        "missing-src": 0,
        "invalid-src": 0,
    }
    for src_name, sub, surface in _PAIRS:
        result = _migrate_one(
            src=cfg_dir / src_name,
            dst=cfg_dir / sub / f"{slug}.toml",
            surface=surface,
            dry_run=args.dry_run,
        )
        summary[result] = summary.get(result, 0) + 1

    log.info(
        "MT-03 migration done: copied=%d skipped=%d missing-src=%d invalid-src=%d",
        summary["copy"],
        summary["skip"],
        summary["missing-src"],
        summary["invalid-src"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
