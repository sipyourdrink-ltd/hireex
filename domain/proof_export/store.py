"""Local receipt and reviewer-answer state. A write transaction serializes grant transitions."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import stat
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import AfterValidator, Field

from .packet import (
    VERSION,
    Consent,
    Day,
    PublicModel,
    digest,
    identifier,
    instant,
    label,
    obj,
    project,
    render,
    serialized,
    timestamp,
)

TABLES = """
CREATE TABLE IF NOT EXISTS grants (
    id TEXT PRIMARY KEY, profile TEXT NOT NULL, scope TEXT NOT NULL, digest TEXT NOT NULL,
    state TEXT NOT NULL, created TEXT NOT NULL, approved TEXT, withdrawn TEXT,
    pending TEXT, accepted TEXT
);
CREATE TABLE IF NOT EXISTS quarantine (
    grant_id TEXT NOT NULL REFERENCES grants(id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL, reason TEXT NOT NULL, PRIMARY KEY(grant_id,fingerprint,reason)
);
"""


class Reply(PublicModel):
    role_id: str
    request_id: str
    recipient: str
    answer: Literal["yes", "no", "unknown"] = "unknown"
    revision: Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")] | None = None
    authority: Literal["unverified", "human", "delegated"] = "unverified"
    intent: Literal["conditions_only", "open_to_talk", "needs_example", "decline"] = (
        "conditions_only"
    )
    source: (
        Annotated[str, Field(max_length=200), AfterValidator(lambda s: label(s, 200))] | None
    ) = None
    date: Day | None = None


def utcnow() -> datetime:
    return datetime.now(UTC)


def source_version(source: dict[str, Any]) -> int | None:
    if "version" not in source:
        return None
    version = source["version"]
    if type(version) is not int or version < 0:
        raise ValueError("Source version must be a nonnegative integer")
    return version


def role_revision(source: dict[str, Any]) -> str:
    """Bind a question to the local role record without exporting its private fields."""
    return "sha256:" + hashlib.sha256(serialized(obj(source.get("role")))).hexdigest()


def publish_local(destination: Path, payload: bytes) -> None:
    """Publish complete, owner-only bytes without ever replacing an existing file."""
    # The temporary file and destination share a filesystem. Linking it publishes
    # the complete contents atomically; an existing file or symlink wins the race.
    with tempfile.NamedTemporaryFile(dir=destination.parent) as staged:
        staged.write(payload)
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, destination)


class Store:
    def __init__(self, directory: Path, profile: str):
        self.profile = identifier(profile)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("Choose an owner-only state directory (0700)")
        self.path = directory / "proof.sqlite3"
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            st = os.fstat(fd)
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_nlink != 1
                or st.st_uid != os.getuid()
                or st.st_mode & 0o077
            ):
                raise ValueError("Choose an owner-only regular receipt database")
        finally:
            os.close(fd)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(TABLES)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def row(self, db: sqlite3.Connection, grant_id: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM grants WHERE id=? AND profile=?", (grant_id, self.profile)
        ).fetchone()
        if not isinstance(row, sqlite3.Row):
            raise ValueError("Unknown grant for this profile")
        return row

    def material(
        self,
        scope: dict[str, Any],
        source: dict[str, Any],
        now: datetime,
    ) -> dict[str, bytes]:
        if scope["version"] != VERSION:
            raise ValueError("Packet version changed; create a new preview")
        if scope.get("source_version") != source_version(source):
            raise ValueError("Source version changed; create a new preview")
        if "role_revision" in scope and scope["role_revision"] != role_revision(source):
            raise ValueError("Role changed; create a new preview")
        consent = Consent.model_validate(scope["consent"])
        packet = project(
            source,
            self.profile,
            scope["selected"],
            consent,
            scope["ask"],
            scope["request_id"],
            now.astimezone(UTC).date(),
        )
        if packet.role.id != scope["role_id"]:
            raise ValueError("Source belongs to a different role")
        return render(packet)

    def preview(
        self,
        source: dict[str, Any],
        selected: list[str],
        recipient: str,
        purpose: str,
        expires_at: str,
        ask: str | None = None,
        *,
        now: datetime | None = None,
    ) -> tuple[dict[str, str], dict[str, bytes]]:
        now = now or utcnow()
        expiry = instant(expires_at)
        if expiry <= now:
            raise ValueError("Grant expiry must be in the future")
        consent = Consent(
            recipient=label(recipient), purpose=label(purpose), expires_at=timestamp(expiry)
        )
        grant_id = str(uuid4())
        scope = {
            "grant": grant_id,
            "profile": self.profile,
            "version": VERSION,
            "source_version": source_version(source),
            "role_id": identifier(obj(source.get("role")).get("id")),
            "selected": sorted(selected),
            "consent": consent.model_dump(),
            "ask": ask,
            "request_id": str(uuid4()) if ask is not None else None,
        }
        if ask is not None:
            scope["role_revision"] = role_revision(source)
        outputs = self.material(scope, source, now)
        fingerprint = digest(scope, outputs)
        with self.transaction() as db:
            db.execute(
                "INSERT INTO grants(id,profile,scope,digest,state,created) VALUES(?,?,?,?,?,?)",
                (grant_id, self.profile, json.dumps(scope), fingerprint, "preview", timestamp(now)),
            )
        return {"grant": grant_id, "digest": fingerprint}, outputs

    def output(
        self,
        grant_id: str,
        source: dict[str, Any],
        fmt: str,
        *,
        confirm: str | None = None,
        destination: Path | None = None,
        now: datetime | None = None,
    ) -> bytes:
        with self.transaction() as db:
            now = now or utcnow()
            row = self.row(db, grant_id)
            scope = obj(json.loads(row["scope"]))
            if row["state"] not in {"preview", "approved"} or now >= instant(
                scope["consent"]["expires_at"]
            ):
                raise ValueError("Grant is unavailable; create a new preview")
            try:
                outputs = self.material(scope, source, now)
                if not hmac.compare_digest(row["digest"], digest(scope, outputs)):
                    raise ValueError("Selected content changed; create a new preview")
            except ValueError:
                # A later restoration of the old input cannot reactivate this grant.
                db.execute("UPDATE grants SET state='changed',pending=NULL WHERE id=?", (grant_id,))
                db.commit()
                raise
            if fmt not in outputs:
                raise ValueError("This format is unavailable for the grant")
            if destination is not None and confirm is None:
                raise ValueError("Confirm the preview before writing a file")
            if confirm is not None:
                if not hmac.compare_digest(row["digest"].encode(), confirm.encode()):
                    raise ValueError("Confirmation does not match the preview")
                db.execute(
                    "UPDATE grants SET state='approved',approved=COALESCE(approved,?) WHERE id=?",
                    (timestamp(now), grant_id),
                )
                if destination is not None:
                    publish_local(destination, outputs[fmt])
            return outputs[fmt]

    def receipt(self, grant_id: str) -> dict[str, Any]:
        with self.transaction() as db:
            row = self.row(db, grant_id)
            count = db.execute(
                "SELECT COUNT(*) FROM quarantine WHERE grant_id=?", (grant_id,)
            ).fetchone()[0]
            return {
                **obj(json.loads(row["scope"])),
                "digest": row["digest"],
                "state": row["state"],
                "created": row["created"],
                "approved": row["approved"],
                "withdrawn": row["withdrawn"],
                "quarantined_replies": count,
            }

    def withdraw(self, grant_id: str) -> None:
        with self.transaction() as db:
            self.row(db, grant_id)
            db.execute(
                "UPDATE grants SET state='withdrawn',withdrawn=COALESCE(withdrawn,?),"
                "pending=NULL WHERE id=?",
                (timestamp(utcnow()), grant_id),
            )

    def delete(self, grant_id: str) -> None:
        with self.transaction() as db:
            self.row(db, grant_id)
            db.execute("DELETE FROM grants WHERE id=?", (grant_id,))

    def _current_request(
        self,
        row: sqlite3.Row,
        scope: dict[str, Any],
        source: dict[str, Any] | None,
        now: datetime,
    ) -> bool:
        # A request ID links the original answer template to the approved revision.
        # Reload and re-render at both stages, even when only the question changed.
        if source is None or scope.get("source_version") is None or not scope.get("role_revision"):
            return False
        try:
            outputs = self.material(scope, source, now)
        except ValueError:
            return False
        return hmac.compare_digest(row["digest"], digest(scope, outputs))

    def reply(
        self,
        grant_id: str,
        incoming: dict[str, Any],
        sender: str,
        *,
        source: dict[str, Any] | None = None,
        confirm: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        with self.transaction() as db:
            now = now or utcnow()
            row = self.row(db, grant_id)
            scope = obj(json.loads(row["scope"]))
            if incoming.get("answer") == "":
                incoming = {**incoming, "answer": "unknown"}
            reply = Reply.model_validate(incoming)
            optional = {"revision", "authority", "intent"}
            body = reply.model_dump(exclude=optional - reply.model_fields_set)
            # Only an independent, request-specific record in the local source can
            # confirm an authority claim. Accepting the answer alone never does.
            verified = (
                source is not None
                and reply.authority in ("human", "delegated")
                and source.get("verified_authority")
                == {
                    "request_id": reply.request_id,
                    "recipient": sender,
                    "authority": reply.authority,
                }
            )
            review = {
                "employer_confirmed": verified,
                "invitation": verified and reply.intent == "open_to_talk",
                "conversation": False,
            }
            fingerprint = hashlib.sha256(
                serialized(
                    {
                        "grant": grant_id,
                        "approved_digest": row["digest"],
                        "sender": sender,
                        "reply": body,
                        "review": review,
                    }
                )
            ).hexdigest()
            reason = None
            if not scope["request_id"] or row["state"] != "approved":
                reason = "inactive_request"
            elif now >= instant(scope["consent"]["expires_at"]):
                reason = "expired_request"
            elif (
                reply.role_id != scope["role_id"]
                or reply.request_id != scope["request_id"]
                or sender != scope["consent"]["recipient"]
                or reply.recipient != sender
            ):
                reason = "role_request_or_recipient_mismatch"
            elif reply.date and not (
                instant(row["created"]).date().isoformat()
                <= reply.date
                <= now.astimezone(UTC).date().isoformat()
            ):
                reason = "stale_or_future_answer_date"
            elif not self._current_request(row, scope, source, now):
                db.execute("UPDATE grants SET pending=NULL WHERE id=?", (grant_id,))
                reason = "unconfirmed_role_revision"
            elif reply.revision is not None and reply.revision != scope["role_revision"]:
                reason = "wrong_role_revision"
            elif row["accepted"]:
                if json.loads(row["accepted"]) == body:
                    return {"status": "duplicate"}
                reason = "conflicting_answer"
            if reason:
                db.execute(
                    "INSERT OR IGNORE INTO quarantine VALUES(?,?,?)",
                    (grant_id, fingerprint, reason),
                )
                return {"status": "quarantined", "reason": reason}
            if confirm is None:
                db.execute("UPDATE grants SET pending=? WHERE id=?", (fingerprint, grant_id))
                return {"status": "preview", "digest": fingerprint, "reply": body, **review}
            if row["pending"] != fingerprint or not hmac.compare_digest(
                confirm.encode(), fingerprint.encode()
            ):
                raise ValueError("Preview this exact answer before accepting it")
            db.execute(
                "UPDATE grants SET accepted=?,pending=NULL WHERE id=?", (json.dumps(body), grant_id)
            )
            return {"status": "accepted", "reply": body, **review}

    def answer(self, grant_id: str) -> dict[str, Any] | None:
        with self.transaction() as db:
            answer = self.row(db, grant_id)["accepted"]
            return obj(json.loads(answer)) if answer else None
