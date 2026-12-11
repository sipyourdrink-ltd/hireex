"""Export, inspect or import a signed company board list."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.config import load_settings
from app.db import close_database, configure_database
from app.services.pack_jobs import export_jobs, import_jobs, job_request
from app.settings_store import SettingsStore, default_settings_data_dir
from domain.packs.format import (
    MAX_BYTES,
    JobEntry,
    Pack,
    PackError,
    SourceEntry,
    build_pack,
    canonical,
    publisher_key,
    read_pack,
)
from domain.packs.sources import (
    Selection,
    export_entries,
    import_sources,
    inspect_sources,
    resolve_user,
)
from domain.proof_export.store import publish_local


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    root.add_argument("--state", type=Path, default=state / "hireex" / "packs")
    commands = root.add_subparsers(dest="command", required=True)

    export = commands.add_parser("export", help="Sign selected boards or job pointers")
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--region", required=True)
    export.add_argument("--role-family", required=True)
    export.add_argument("--language", required=True)
    export.add_argument(
        "--job",
        action="append",
        type=UUID,
        default=[],
        metavar="POSTING_UUID",
        help="Export a job pointer; add --select or --adapter to include company boards",
    )

    inspect = commands.add_parser("inspect", help="Verify a pack and show its scope and counts")
    inspect.add_argument("pack", type=Path)

    import_command = commands.add_parser("import", help="Preview or import selected boards")
    import_command.add_argument("pack", type=Path)
    import_command.add_argument("--confirm", help="Publisher key ID shown in the preview")

    for command in (export, import_command):
        command.add_argument("--user", type=UUID)
        command.add_argument("--select", action="append", default=[], metavar="ADAPTER:SLUG")
        command.add_argument("--adapter", action="append", default=[], metavar="ADAPTER")
    return root


def _inspect(
    pack: Pack, selection: Selection
) -> tuple[dict[str, Any], list[SourceEntry], list[JobEntry]]:
    summary, sources = inspect_sources(pack, selection)
    jobs = [entry for entry in pack.entries if isinstance(entry, JobEntry)]
    valid = [entry for entry in jobs if job_request(entry) is not None]
    selected = [
        entry
        for entry in valid
        if not selection.boards and (not selection.adapters or entry.adapter in selection.adapters)
    ]
    summary["valid"] += len(valid)
    summary["skipped"] += len(jobs) - len(valid)
    summary["selected"] += len(selected)
    return summary, sources, selected


async def run(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "inspect":
        summary, _, _ = _inspect(read_pack(args.pack), Selection())
        return summary

    selection = Selection.from_args(args)
    if args.command == "import":
        pack = read_pack(args.pack)
        summary, chosen, jobs = _inspect(pack, selection)
        if args.confirm is None:
            return summary
        if args.confirm != pack.publisher.key_id:
            raise PackError("Confirmation does not match the publisher key ID.")

    settings = load_settings(os.environ)
    store = SettingsStore(settings.data_dir or default_settings_data_dir())
    configure_database(settings.database_url)
    try:
        user = await resolve_user(args.user)
        if args.command == "import":
            counts = await import_sources(store, user, chosen)
            job_counts = await import_jobs(store, user, jobs)
            return {**summary, **asdict(counts), **asdict(job_counts)}

        entries: list[dict[str, Any]] = []
        if not args.job or selection.adapters or selection.boards:
            entries.extend(export_entries(await store.get(user), selection))
        entries.extend(await export_jobs(user, args.job))
        scope = {"region": args.region, "role_family": args.role_family, "language": args.language}
        envelope = build_pack(publisher_key(args.state), scope, entries)
        data = canonical(envelope) + b"\n"
        if len(data) > MAX_BYTES:
            raise PackError("Selected entries exceed the 1 MB pack limit.")
        publish_local(args.output, data)
        return {"key_id": envelope["publisher"]["key_id"], "exported": len(entries)}
    finally:
        await close_database()


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        print(json.dumps(asyncio.run(run(args)), ensure_ascii=False, sort_keys=True))
    except PackError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except FileExistsError:
        print("Output already exists. Choose a new filename.", file=sys.stderr)
        return 2
    except (ValueError, OSError, SQLAlchemyError) as exc:
        print(f"Pack operation failed ({type(exc).__name__}).", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
