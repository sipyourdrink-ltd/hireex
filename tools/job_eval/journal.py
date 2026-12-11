"""Durable attempt reservation and source receipts. Only one local writer runs at a time."""

import fcntl
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from offline_review import COST, TrialError, compact


def stamp():
    return datetime.now(UTC).isoformat(timespec="microseconds")


@contextmanager
def open_journal(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    db_path = directory / "trial.sqlite"
    if not db_path.exists() and any(
        (directory / name).exists() for name in ("controls.json", "R.json", "A.json", "B.json")
    ):
        raise TrialError(
            "Output directory already contains unrelated prediction or controls files."
        )
    with (directory / "writer.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise TrialError("Another process is running or exporting this trial.") from exc
        db = sqlite3.connect(db_path)
        try:
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            if not app_id and not db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone():
                db.execute("PRAGMA application_id=1213735222")
            elif app_id != 1213735222:
                raise TrialError("This SQLite file does not belong to a Hireex v0 comparison.")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS configuration (
                    id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS final_identity (
                    id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS warmups (
                    session INTEGER PRIMARY KEY, started_at TEXT NOT NULL, body TEXT);
                CREATE TABLE IF NOT EXISTS attempts (
                    seq INTEGER PRIMARY KEY, task TEXT NOT NULL, mode TEXT NOT NULL,
                    started_at TEXT NOT NULL, finished_at TEXT, row TEXT, trace TEXT,
                    UNIQUE(task, mode));
                CREATE TABLE IF NOT EXISTS calls (
                    seq INTEGER NOT NULL REFERENCES attempts(seq), ordinal INTEGER NOT NULL,
                    began TEXT NOT NULL, request_hash TEXT NOT NULL, trigger TEXT, body TEXT,
                    PRIMARY KEY(seq, ordinal));
            """)
            yield Journal(db)
        finally:
            db.close()


class Journal:
    def __init__(self, db):
        self.db = db

    def config(self):
        row = self.db.execute("SELECT body FROM configuration WHERE id=1").fetchone()
        return None if row is None else json.loads(row[0])

    def set_config(self, config):
        with self.db:
            self.db.execute("INSERT INTO configuration VALUES (1, ?)", (compact(config),))

    def seal(self, identity):
        # The first terminal identity check is permanent, including a mismatch.
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO final_identity VALUES (1,?)", (compact(identity),)
            )

    def seal_value(self):
        row = self.db.execute("SELECT body FROM final_identity WHERE id=1").fetchone()
        return json.loads(row[0]) if row else None

    def new_warmup(self):
        with self.db:
            return self.db.execute(
                "INSERT INTO warmups(started_at) VALUES (?)", (stamp(),)
            ).lastrowid

    def warmup_result(self, session, rows):
        with self.db:
            self.db.execute("UPDATE warmups SET body=? WHERE session=?", (compact(rows), session))

    def reserve(self, seq, task, mode):
        with self.db:
            self.db.execute(
                "INSERT INTO attempts(seq,task,mode,started_at) VALUES (?,?,?,?)",
                (seq, task["id"], mode, stamp()),
            )

    def reserve_call(self, seq, ordinal, request_hash, trigger):
        with self.db:
            self.db.execute(
                "INSERT INTO calls VALUES (?,?,?,?,?, NULL)",
                (seq, ordinal, stamp(), request_hash, trigger),
            )

    def receive(self, seq, ordinal, result):
        with self.db:
            cursor = self.db.execute(
                "UPDATE calls SET body=? WHERE seq=? AND ordinal=? AND body IS NULL",
                (compact(result), seq, ordinal),
            )
            if cursor.rowcount != 1:
                raise TrialError("Call receipt has no unique outstanding dispatch reservation.")

    def finish(self, seq, row, trace):
        with self.db:
            cursor = self.db.execute(
                "UPDATE attempts SET finished_at=?, row=?, trace=? WHERE seq=? AND row IS NULL",
                (stamp(), compact(row), compact(trace), seq),
            )
            if cursor.rowcount != 1:
                raise TrialError("Attempt was already finalized or never reserved.")

    def finish_interruptions(self, tasks, normalize):
        pending = self.db.execute(
            "SELECT seq, task, mode FROM attempts WHERE row IS NULL ORDER BY seq"
        ).fetchall()
        for seq, task, mode in pending:
            calls = self.call_rows(seq)
            known = [c["receipt"] for c in calls if c["receipt"] is not None]
            complete = len(known) == len(calls)
            token_counts = [c["tokens"] for c in known]
            tokens = sum(token_counts) if complete and None not in token_counts else None
            row = {
                "id": task,
                "status": "failure",
                "calls": len(calls) if complete else None,
                "tokens": tokens,
                "wall_ms": None,
                "cost": dict(COST),
                "actual_mutations": [],
                "privacy_violation": False,
                "before_final": [],
                "final": None,
                "final_answers": 0,
                "failure_trace": "Process interrupted before final receipt; "
                "attempt consumed. Missing counters and elapsed time are unknown.",
            }
            trace = {
                "initial": None,
                "final": None,
                "recovered": True,
                "dispatch_reservations": len(calls),
                "completed_call_receipts": len(known),
            }
            if known and known[0].get("decision") is not None:
                native = known[0]["decision"]
                mapped, provenance = normalize(tasks[task], native, actual_mutations=[])
                trace["initial"] = {"native": native, "normalized": mapped, "mapping": provenance}
                if mode == "B":
                    row["before_final"] = [mapped]
            if len(calls) == 2 and complete:
                row["trigger"] = calls[1]["trigger"]
            self.finish(seq, row, trace)

    def call_rows(self, seq):
        rows = self.db.execute(
            "SELECT ordinal,began,request_hash,trigger,body FROM calls "
            "WHERE seq=? ORDER BY ordinal",
            (seq,),
        )
        return [
            {
                "ordinal": n,
                "began": at,
                "request_sha256": digest,
                "trigger": trigger,
                "receipt": json.loads(body) if body is not None else None,
            }
            for n, at, digest, trigger, body in rows
        ]

    def records(self):
        rows = self.db.execute(
            "SELECT seq,task,mode,started_at,finished_at,row,trace FROM attempts ORDER BY seq"
        )
        return [
            {
                "seq": seq,
                "task": task,
                "mode": mode,
                "started_at": began,
                "finished_at": ended,
                "row": json.loads(row) if row is not None else None,
                "trace": json.loads(trace) if trace is not None else None,
                "calls": self.call_rows(seq),
            }
            for seq, task, mode, began, ended, row, trace in rows
        ]

    def sessions(self):
        return [
            {"session": n, "started_at": at, "warmup": json.loads(v) if v else None}
            for n, at, v in self.db.execute("SELECT * FROM warmups ORDER BY session")
        ]


def write_json(path, value):
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    directory_fd = os.open(Path(path).parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
