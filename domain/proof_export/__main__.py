"""Run with python -m domain.proof_export. All input, output and receipts stay local."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from .packet import FORMATS, Packet, obj, public_error, serialized
from .store import Store


def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def load(path: str) -> dict[str, Any]:
    stream = sys.stdin.buffer if path == "-" else None
    if stream is None:
        with Path(path).open("rb") as file:
            raw = file.read(512_001)
    else:
        raw = stream.read(512_001)
    if len(raw) > 512_000:
        raise ValueError("Input exceeds 512 KB")
    return obj(json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    root.add_argument(
        "--state",
        type=Path,
        default=home / "hireex/proof-export",
        help="Private local directory for consent receipts and accepted answers",
    )
    root.add_argument("--profile", help="Local profile identifier")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("schema", help="Print the public JSON Schema")
    preview = commands.add_parser("preview", help="Preview every exact representation locally")
    preview.add_argument("source", help="Local proof source JSON path, or - for stdin")
    preview.add_argument("--recipient", required=True)
    preview.add_argument("--purpose", required=True)
    preview.add_argument("--expires", required=True, help="Timezone-aware ISO 8601 timestamp")
    preview.add_argument(
        "--field",
        action="append",
        default=[],
        help="Explicitly include one share_now field; repeat to include more",
    )
    preview.add_argument("--ask", help="Field ID of one selected question to send a request for")
    for action in ("show", "export"):
        command = commands.add_parser(action, help=f"{action.title()} one exact representation")
        command.add_argument("grant")
        command.add_argument("source")
        command.add_argument("--format", choices=FORMATS, required=True)
        if action == "export":
            command.add_argument("--confirm", required=True, help="Digest from the preview")
            command.add_argument(
                "--output",
                type=Path,
                help="Create a new owner-only local file after confirmation; fails if it exists",
            )
    for action in ("receipt", "withdraw", "delete", "answer"):
        commands.add_parser(action).add_argument("grant")
    for action in ("preview-answer", "accept-answer"):
        command = commands.add_parser(action)
        command.add_argument("grant")
        command.add_argument("reply", help="JSON attachment or pasted reply object (- for stdin)")
        command.add_argument(
            "--from",
            dest="sender",
            required=True,
            help="Actual correspondent identifier, independently checked by you",
        )
        command.add_argument(
            "--source",
            required=True,
            help="Current versioned local proof source JSON for this request",
        )
        if action == "accept-answer":
            command.add_argument("--confirm", required=True, help="Digest from preview-answer")
    return root


def main(argv: list[str] | None = None) -> int:
    cli = parser()
    args = cli.parse_args(argv)
    try:
        if args.command == "schema":
            schema = Packet.model_json_schema()
            schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
            sys.stdout.buffer.write(serialized(schema))
            return 0
        if not args.profile:
            cli.error("--profile is required for local grants")
        store = Store(args.state, args.profile)
        if args.command == "preview":
            receipt, outputs = store.preview(
                load(args.source), args.field, args.recipient, args.purpose, args.expires, args.ask
            )
            for fmt in FORMATS:
                if fmt in outputs:
                    sys.stdout.buffer.write(f"--- {fmt} ({len(outputs[fmt])} bytes) ---\n".encode())
                    sys.stdout.buffer.write(outputs[fmt])
            sys.stdout.buffer.flush()
            sys.stderr.buffer.write(serialized(receipt))
        elif args.command in ("show", "export"):
            destination = getattr(args, "output", None)
            payload = store.output(
                args.grant,
                load(args.source),
                args.format,
                confirm=getattr(args, "confirm", None),
                destination=destination,
            )
            if destination is None:
                sys.stdout.buffer.write(payload)
        elif args.command in ("receipt", "answer"):
            result = (
                store.receipt(args.grant) if args.command == "receipt" else store.answer(args.grant)
            )
            sys.stdout.buffer.write(serialized(result))
        elif args.command in ("withdraw", "delete"):
            if args.command == "withdraw":
                store.withdraw(args.grant)
            else:
                store.delete(args.grant)
            print("Local grant closed. Delivered copies remain with their recipients.")
        else:
            answer = store.reply(
                args.grant,
                load(args.reply),
                args.sender,
                source=load(args.source),
                confirm=getattr(args, "confirm", None),
            )
            sys.stdout.buffer.write(serialized(answer))
            return 3 if answer["status"] == "quarantined" else 0
    except FileExistsError:
        print("Output already exists. Choose a new filename.", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(f"Local file or receipt operation failed ({type(exc).__name__})", file=sys.stderr)
        return 2
    except (ValueError, RecursionError) as exc:
        message = public_error(exc) if isinstance(exc, ValueError) else "JSON is too deeply nested"
        print(message, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
