"""Offline, synthetic contracts for the local candidate and reviewer CLIs."""

from __future__ import annotations

import contextlib
import copy
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

from domain.proof_export.packet import FORMATS, Consent, Packet, project, render
from domain.proof_export.store import Store

DOCS = Path(__file__).resolve().parents[1] / "docs/proof-export"
NOW = datetime(2030, 1, 1, tzinfo=UTC)
EXPIRY = NOW + timedelta(days=2)
RECIPIENT = "reviewer@example.invalid"
SELECTION = ["work-location", "work-sample", "attestation", "budget"]
PRIVATE = "PRIVATE_SENTINEL_718"


class Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.nodes = []

    def handle_starttag(self, tag, attrs):
        self.nodes.append((tag, dict(attrs)))


class ProofExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = Store(self.root / "state", "sample-a")
        self.source = json.loads((DOCS / "source.example.json").read_text())
        self.source["role"]["metadata"] = {"hidden": PRIVATE}
        self.source["fields"]["work-sample"]["source_url"] = "https://private.invalid/" + PRIVATE
        self.source["fields"]["attestation"]["source_path"] = PRIVATE
        self.source["fields"]["notes"]["value"] = PRIVATE
        self.source["fields"]["work-sample"]["summary"] = "Équipe <em>production</em> & 平台"

    def preview(self, fields=SELECTION, *, ask="budget", **kw):
        return self.store.preview(
            self.source, fields, RECIPIENT, "Role review", EXPIRY.isoformat(), ask, now=NOW, **kw
        )

    def approved(self):
        receipt, blobs = self.preview()
        self.store.output(
            receipt["grant"], self.source, "request", confirm=receipt["digest"], now=NOW
        )
        request = json.loads(blobs["json"])["request"]
        reply = {
            "request_id": request["id"],
            "role_id": "sre-17",
            "recipient": RECIPIENT,
            "answer": "yes",
            "source": "Hiring team's published band",
            "date": "2030-01-01",
        }
        return receipt["grant"], reply

    def test_projection_exact_bytes_and_minimal_receipt(self):
        receipt, blobs = self.preview()
        grant = receipt["grant"]
        for fmt in FORMATS:
            self.assertEqual(self.store.output(grant, self.source, fmt, now=NOW), blobs[fmt])
            exported = self.store.output(
                grant, self.source, fmt, confirm=receipt["digest"], now=NOW
            )
            self.assertEqual(exported, blobs[fmt])
            for forbidden in [PRIVATE.encode(), b"source_url", b"source_path", b"private.invalid"]:
                self.assertNotIn(forbidden, exported)
        body = Packet.model_validate_json(blobs["json"])
        self.assertEqual(body.evidence[0].basis, "self_reported")
        self.assertEqual(body.evidence[1].freshness, "stale")
        self.assertIn("Équipe <em>production</em> & 平台".encode(), blobs["email"])
        self.assertNotIn(b"<em>production", blobs["html"])
        self.assertNotIn("Équipe".encode(), blobs["request"])
        parser = Markup()
        parser.feed(blobs["html"].decode())
        self.assertTrue({"main", "h1", "h2", "ul"} <= {tag for tag, _ in parser.nodes})
        self.assertFalse({"a", "img", "script", "iframe"} & {tag for tag, _ in parser.nodes})
        self.assertFalse(any({"src", "href"} & attrs.keys() for _, attrs in parser.nodes))
        for rule in (b"@media print", b"@page", b"break-inside:avoid", b"overflow-wrap:anywhere"):
            self.assertIn(rule, blobs["html"])
        self.assertNotIn(b"overflow:hidden", blobs["html"])
        trail = json.dumps(self.store.receipt(grant))
        for secret in (PRIVATE, "J’ai", "Hiring team's", "production service"):
            self.assertNotIn(secret, trail)
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.path.parent.stat().st_mode & 0o777, 0o700)

    def test_default_selection_empty_and_unselected_links_stay_local(self):
        receipt, outputs = self.preview([], ask=None)
        body = json.loads(outputs["json"])
        self.assertEqual(
            [body[k] for k in ("candidate_constraints", "evidence", "unknowns")], [[], [], []]
        )
        self.assertIsNone(body["request"])
        self.assertNotIn("request", outputs)
        for blob in outputs.values():
            self.assertNotIn(b"incident", blob)
            self.assertNotIn(PRIVATE.encode(), blob)
        self.source["fields"]["notes"]["value"] += "hidden change"
        self.assertEqual(
            self.store.output(
                receipt["grant"], self.source, "json", confirm=receipt["digest"], now=NOW
            ),
            outputs["json"],
        )

    def test_output_file_is_exclusive_and_requires_current_consent(self):
        receipt, blobs = self.preview()
        grant = receipt["grant"]
        target = self.root / "proof.html"
        options = {"now": NOW, "destination": target}
        for token in (None, "wrong"):
            with self.assertRaises(ValueError):
                self.store.output(grant, self.source, "html", confirm=token, **options)
            self.assertFalse(target.exists())
        target.write_bytes(b"already here")
        with self.assertRaises(FileExistsError):
            self.store.output(grant, self.source, "html", confirm=receipt["digest"], **options)
        self.assertEqual(target.read_bytes(), b"already here")
        self.assertEqual(self.store.receipt(grant)["state"], "preview")
        target.unlink()
        self.store.output(grant, self.source, "html", confirm=receipt["digest"], **options)
        self.assertEqual(target.read_bytes(), blobs["html"])
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.receipt(grant)["state"], "approved")
        self.store.withdraw(grant)
        with self.assertRaises(ValueError):
            self.store.output(grant, self.source, "html", confirm=receipt["digest"], **options)
        self.assertEqual(target.read_bytes(), blobs["html"])

    def test_bad_input_fails_closed(self):
        for fields, ask in [
            (["notes"], None),
            (["absent"], None),
            ([], "budget"),
            (["budget", "budget"], None),
            (["budget"] * 6, None),
        ]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.preview(fields, ask=ask)
        row = self.source["fields"]["work-sample"]
        for key, bad in (
            ("disclosure", "ask_first"),
            ("as_of", "2100-12-01"),
            ("summary", {"hidden": PRIVATE}),
            ("valid_through", "2000-01-01"),
            ("summary", "work [photo](file:///private)"),
            ("kind", "archive"),
        ):
            original = row[key]
            row[key] = bad
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                self.preview()
            row[key] = original
        with self.assertRaises(ValueError):
            self.store.preview(self.source, [], RECIPIENT, "Review", "2031-01-01", now=NOW)
        with self.assertRaises(ValueError):
            self.store.preview(self.source, [], RECIPIENT, "Review", NOW.isoformat(), now=NOW)

    def test_scope_revision_expiry_cancellation_and_deletion(self):
        receipt, _ = self.preview()
        grant = receipt["grant"]
        scopes = [
            self.store.preview(
                self.source, [], RECIPIENT, "Role review", EXPIRY.isoformat(), now=NOW
            ),
            self.store.preview(
                self.source,
                SELECTION,
                "other",
                "Role review",
                EXPIRY.isoformat(),
                "budget",
                now=NOW,
            ),
            self.store.preview(
                self.source,
                SELECTION,
                RECIPIENT,
                "Other purpose",
                EXPIRY.isoformat(),
                "budget",
                now=NOW,
            ),
            self.store.preview(
                self.source,
                SELECTION,
                RECIPIENT,
                "Role review",
                (EXPIRY + timedelta(days=1)).isoformat(),
                "budget",
                now=NOW,
            ),
        ]
        for other, _ in scopes:
            with self.assertRaises(ValueError):
                self.store.output(
                    other["grant"], self.source, "email", confirm=receipt["digest"], now=NOW
                )
        with self.assertRaises(ValueError):
            self.store.output(grant, self.source, "json", confirm=receipt["digest"], now=EXPIRY)
        self.store.withdraw(grant)
        with self.assertRaises(ValueError):
            self.store.output(grant, self.source, "json", confirm=receipt["digest"], now=NOW)
        self.store.delete(grant)
        with self.assertRaises(ValueError):
            self.store.receipt(grant)
        receipt, _ = self.preview()
        changed = copy.deepcopy(self.source)
        changed["fields"]["work-location"]["value"] = "A different city"
        for source in (changed, self.source):
            with self.assertRaises(ValueError):
                self.store.output(
                    receipt["grant"], source, "json", confirm=receipt["digest"], now=NOW
                )

    def test_source_revision_changes_invalidate_identical_selected_content(self):
        receipt, _ = self.preview()
        for version in (2, 1):
            self.source["version"] = version
            with self.assertRaises(ValueError):
                self.store.output(
                    receipt["grant"], self.source, "json", confirm=receipt["digest"], now=NOW
                )
        for invalid in (None, True, -1, "2"):
            self.source["version"] = invalid
            with self.assertRaisesRegex(ValueError, "nonnegative integer"):
                self.preview()
        del self.source["version"]
        legacy, _ = self.preview()
        self.store.output(legacy["grant"], self.source, "json", confirm=legacy["digest"], now=NOW)

    def test_evidence_age_crossing_and_profile_isolation(self):
        self.source["fields"]["work-sample"]["valid_through"] = NOW.date().isoformat()
        receipt, _ = self.preview()
        other = Store(self.store.path.parent, "sample-b")
        for operation in (other.receipt, other.withdraw, other.delete):
            with self.assertRaises(ValueError):
                operation(receipt["grant"])
        with self.assertRaises(ValueError):
            other.output(receipt["grant"], self.source, "json", confirm=receipt["digest"], now=NOW)
        with self.assertRaises(ValueError):
            other.preview(self.source, [], RECIPIENT, "Review", EXPIRY.isoformat(), now=NOW)
        source_b = {**self.source, "profile_id": "sample-b"}
        other_receipt, _ = other.preview(
            source_b, [], RECIPIENT, "Review", EXPIRY.isoformat(), now=NOW
        )
        with self.assertRaises(ValueError):
            other.output(
                other_receipt["grant"], source_b, "json", confirm=receipt["digest"], now=NOW
            )
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.output(
                receipt["grant"],
                self.source,
                "html",
                confirm=receipt["digest"],
                now=NOW + timedelta(days=1),
            )

    def test_reply_requires_the_current_role_and_approved_question(self):
        grant, reply = self.approved()
        revision = self.store.receipt(grant)["role_revision"]
        wrong_question = copy.deepcopy(self.source)
        wrong_question["fields"]["budget"]["question"] = "Is this a different role?"
        for current in (
            None,
            {**self.source, "version": 2},
            {**self.source, "version": True},
            {**self.source, "profile_id": "sample-b"},
            {**self.source, "role": {**self.source["role"], "id": "other"}},
            {**self.source, "role": {**self.source["role"], "title": "New position"}},
            {**self.source, "role": {**self.source["role"], "location": "London"}},
            wrong_question,
        ):
            with self.subTest(current=current):
                result = self.store.reply(grant, reply, RECIPIENT, source=current, now=NOW)
                self.assertEqual(result["status"], "quarantined")
                self.assertIsNone(self.store.answer(grant))
        wrong = dict(reply, revision="sha256:" + "0" * 64)
        result = self.store.reply(grant, wrong, RECIPIENT, source=self.source, now=NOW)
        self.assertEqual(result["status"], "quarantined")
        self.source["fields"]["notes"]["value"] = "Unselected note changed"
        current = dict(reply, revision=revision)
        preview = self.store.reply(grant, current, RECIPIENT, source=self.source, now=NOW)
        self.assertEqual(preview["status"], "preview")
        self.assertNotIn(PRIVATE, json.dumps(preview))

    def test_reply_cannot_skip_source_check_even_on_an_accepted_duplicate(self):
        grant, reply = self.approved()
        missing = self.store.reply(grant, reply, RECIPIENT, now=NOW)
        self.assertEqual(missing["status"], "quarantined")
        preview = self.store.reply(grant, reply, RECIPIENT, source=self.source, now=NOW)
        self.store.reply(
            grant, reply, RECIPIENT, source=self.source, now=NOW, confirm=preview["digest"]
        )
        self.source["version"] += 1
        stale = self.store.reply(grant, reply, RECIPIENT, source=self.source, now=NOW)
        self.assertEqual(stale["status"], "quarantined")
        self.assertEqual(self.store.answer(grant), reply)

    def test_unversioned_reply_is_quarantined_even_if_both_versions_are_absent(self):
        del self.source["version"]
        grant, reply = self.approved()
        result = self.store.reply(grant, reply, RECIPIENT, source=self.source, now=NOW)
        self.assertEqual(result["status"], "quarantined")
        self.assertIsNone(self.store.answer(grant))

    def test_partial_answer_remains_unknown(self):
        grant, reply = self.approved()
        del reply["answer"]
        for partial in (reply, dict(reply, answer="")):
            preview = self.store.reply(grant, partial, RECIPIENT, source=self.source, now=NOW)
            self.assertEqual(preview["reply"]["answer"], "unknown")
            self.assertFalse(preview["employer_confirmed"])
            self.assertIsNone(self.store.answer(grant))

    def test_claimed_authority_does_not_verify_itself(self):
        grant, reply = self.approved()
        reply.update(authority="human", intent="open_to_talk")
        args = dict(source=self.source, now=NOW)
        preview = self.store.reply(grant, reply, RECIPIENT, **args)
        self.assertFalse(preview["employer_confirmed"])
        self.assertFalse(preview["invitation"])
        for field in ("employer_confirmed", "conversation", "verified_authority"):
            with self.assertRaises(ValueError):
                self.store.reply(grant, {**reply, field: True}, RECIPIENT, **args)
        result = self.store.reply(grant, reply, RECIPIENT, confirm=preview["digest"], **args)
        self.assertFalse(result["employer_confirmed"])
        self.assertFalse(result["invitation"])

    def test_locally_checked_invitation_is_not_a_conversation(self):
        grant, reply = self.approved()
        reply.update(authority="delegated", intent="open_to_talk")
        args = dict(source=self.source, now=NOW)
        self.source["verified_authority"] = {
            "request_id": "different",
            "recipient": RECIPIENT,
            "authority": "delegated",
        }
        before = self.store.reply(grant, reply, RECIPIENT, **args)
        self.assertFalse(before["employer_confirmed"])
        self.source["verified_authority"]["request_id"] = reply["request_id"]
        with self.assertRaises(ValueError):
            self.store.reply(grant, reply, RECIPIENT, confirm=before["digest"], **args)
        preview = self.store.reply(grant, reply, RECIPIENT, **args)
        result = self.store.reply(grant, reply, RECIPIENT, confirm=preview["digest"], **args)
        self.assertTrue(result["employer_confirmed"])
        self.assertTrue(result["invitation"])
        self.assertFalse(result["conversation"])

    def test_review_preview_accept_duplicate_conflict_and_withdrawal(self):
        grant, reply = self.approved()
        for choice in ("no", "unknown", "yes"):
            reply["answer"] = choice
            pending = self.store.reply(grant, reply, RECIPIENT, source=self.source, now=NOW)
            self.assertEqual(pending["reply"]["answer"], choice)
            self.assertIsNone(self.store.answer(grant))
        with self.assertRaises(ValueError):
            self.store.reply(
                grant,
                {**reply, "answer": "no"},
                RECIPIENT,
                source=self.source,
                confirm=pending["digest"],
                now=NOW,
            )
        result = self.store.reply(
            grant, reply, RECIPIENT, source=self.source, confirm=pending["digest"], now=NOW
        )
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.store.answer(grant), reply)
        self.assertEqual(
            self.store.reply(grant, reply, RECIPIENT, source=self.source, now=NOW)["status"],
            "duplicate",
        )
        conflict = self.store.reply(
            grant, {**reply, "answer": "no"}, RECIPIENT, source=self.source, now=NOW
        )
        self.assertEqual(conflict["reason"], "conflicting_answer")
        self.store.withdraw(grant)
        self.assertEqual(
            self.store.reply(grant, reply, RECIPIENT, source=self.source, now=NOW)["reason"],
            "inactive_request",
        )
        with self.assertRaises(ValueError):
            self.store.output(grant, self.source, "email", confirm="wrong", now=NOW)
        self.store.delete(grant)
        with contextlib.closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM quarantine").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM grants").fetchone()[0], 0)

    def test_forwarded_wrong_role_wrong_request_stale_and_expired_answers(self):
        grant, reply = self.approved()
        first_source = copy.deepcopy(self.source)
        self.source["role"]["id"] = "sre-18"
        grant_two, _ = self.approved()
        cases = [
            (grant, reply, "forwarded@example.invalid", NOW),
            (grant_two, reply, RECIPIENT, NOW),
            (grant, {**reply, "request_id": "another"}, RECIPIENT, NOW),
            (grant, {**reply, "recipient": "another"}, RECIPIENT, NOW),
            (grant, {**reply, "date": "2029-12-31"}, RECIPIENT, NOW),
            (grant, reply, RECIPIENT, EXPIRY),
        ]
        for grant_id, incoming, sender, moment in cases:
            current = self.source if grant_id == grant_two else first_source
            for _ in range(2):
                outcome = self.store.reply(grant_id, incoming, sender, source=current, now=moment)
                self.assertEqual(outcome["status"], "quarantined")
                self.assertNotEqual(outcome["reason"], "unconfirmed_role_revision")
        self.assertEqual(self.store.receipt(grant)["quarantined_replies"], 5)
        self.assertEqual(self.store.receipt(grant_two)["quarantined_replies"], 1)
        self.assertIsNone(self.store.answer(grant))
        self.assertIsNone(self.store.answer(grant_two))
        for bad in ({"answer": "maybe"}, {"source": {"raw": PRIVATE}}, {"date": "2030-02-30"}):
            with self.assertRaises(ValueError):
                self.store.reply(grant, {**reply, **bad}, RECIPIENT, source=first_source, now=NOW)

    def test_published_schema_examples_and_request_topics(self):
        schema = json.loads((DOCS / "packet-0.1.schema.json").read_text())
        self.assertEqual(
            schema,
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                **Packet.model_json_schema(),
            },
        )
        original = (DOCS / "packet.example.json").read_bytes()
        self.assertEqual(render(Packet.model_validate_json(original))["json"], original)
        for topic in (
            "location",
            "compensation_overlap",
            "credentials",
            "acceptable_proof",
            "timeline",
        ):
            self.source["fields"]["budget"]["topic"] = topic
            consent = Consent(
                recipient=RECIPIENT, purpose="Role review", expires_at=EXPIRY.isoformat()
            )
            packet = project(
                self.source, "sample-a", ["budget"], consent, "budget", "request-1", NOW.date()
            )
            self.assertEqual(packet.request.topic, topic)
            self.assertIn(b"yes, no or unknown", render(packet)["request"])

    def test_cli_in_fresh_processes_exact_bytes_manual_reply_and_no_state_for_schema(self):
        source_path = self.root / "source.json"
        source_path.write_text(json.dumps(self.source))
        state = self.root / "cli-private"

        def run(*args, data=None, expected=0):
            cmd = [
                sys.executable,
                "-m",
                "domain.proof_export",
                "--state",
                str(state),
                "--profile",
                "sample-a",
                *args,
            ]
            result = subprocess.run(cmd, input=data, capture_output=True, check=False)
            self.assertEqual(result.returncode, expected, result.stderr.decode())
            return result

        run("schema")
        self.assertFalse(state.exists())
        raw = run(
            "preview",
            str(source_path),
            "--field",
            "budget",
            "--ask",
            "budget",
            "--recipient",
            RECIPIENT,
            "--purpose",
            "Role review",
            "--expires",
            "2099-01-01T00:00:00Z",
        )
        receipt = json.loads(raw.stderr)
        grant, digest = receipt["grant"], receipt["digest"]
        run(
            "export",
            grant,
            str(source_path),
            "--format",
            "json",
            "--confirm",
            "unapproved",
            expected=2,
        )
        for fmt in FORMATS:
            shown = run("show", grant, str(source_path), "--format", fmt).stdout
            output = run(
                "export", grant, str(source_path), "--format", fmt, "--confirm", digest
            ).stdout
            self.assertIn(f"--- {fmt} ({len(shown)} bytes) ---\n".encode() + shown, raw.stdout)
            self.assertEqual(shown, output)
        target = self.root / "packet.json"
        export_file = (
            "export",
            grant,
            str(source_path),
            "--format",
            "json",
            "--confirm",
            digest,
            "--output",
            str(target),
        )
        self.assertEqual(run(*export_file).stdout, b"")
        self.assertEqual(
            target.read_bytes(), run("show", grant, str(source_path), "--format", "json").stdout
        )
        self.assertIn(b"already exists", run(*export_file, expected=2).stderr)
        body = json.loads(run("show", grant, str(source_path), "--format", "json").stdout)
        reply = json.dumps(
            {
                "role_id": body["role"]["id"],
                "request_id": body["request"]["id"],
                "recipient": RECIPIENT,
                "answer": "unknown",
            }
        ).encode()
        args = (grant, "-", "--from", RECIPIENT, "--source", str(source_path))
        run("preview-answer", grant, "-", "--from", RECIPIENT, data=reply, expected=2)
        pending = json.loads(run("preview-answer", *args, data=reply).stdout)
        source_path.write_text(json.dumps({**self.source, "version": 2}))
        stale = run("accept-answer", *args, "--confirm", pending["digest"], data=reply, expected=3)
        self.assertEqual(json.loads(stale.stdout)["status"], "quarantined")
        self.assertIsNone(json.loads(run("answer", grant).stdout))
        run("preview-answer", *args, data=reply, expected=3)
        source_path.write_text(json.dumps(self.source))
        run("accept-answer", *args, "--confirm", pending["digest"], data=reply, expected=2)
        pending = json.loads(run("preview-answer", *args, data=reply).stdout)
        run("accept-answer", *args, "--confirm", pending["digest"], data=reply)
        self.assertEqual(json.loads(run("answer", grant).stdout)["answer"], "unknown")
        run(
            "preview-answer",
            grant,
            "-",
            "--from",
            "other",
            "--source",
            str(source_path),
            data=reply,
            expected=3,
        )
        malformed = run(
            "preview",
            "-",
            "--recipient",
            "r",
            "--purpose",
            "p",
            "--expires",
            "2099-01-01T00:00:00Z",
            data=b'{"role":{},"role":{}}',
            expected=2,
        )
        self.assertIn(b"Duplicate JSON key", malformed.stderr)
        run("withdraw", grant)
        self.assertFalse(
            run(
                "export",
                grant,
                str(source_path),
                "--format",
                "html",
                "--confirm",
                digest,
                expected=2,
            ).stdout
        )
        run("delete", grant)
        run("receipt", grant, expected=2)
