"""The export names the account and says where every exported posting came from."""

from __future__ import annotations

from pathlib import Path

from app.db import session_scope
from app.tables.jobs import upsert_posting
from domain.jobs import normalize_posting
from test_account_erasure import _admin, _service, _user
from test_account_erasure import app_role_database as app_role_database
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_privacy import _posting_payload, _seed_user

_CREDIT = {"source", "attribution", "url"}


async def test_export_has_email_observations_and_posting_credit(
    app_role_database: str, tmp_path: Path
) -> None:
    url = app_role_database
    user_id = await _user(url, "export.person@example.test")
    other_id = await _user(url, "another.person@example.test")
    acted_on = await _seed_user(user_id, tmp_path, "exporter")
    async with session_scope(user_id=user_id) as session:
        payload = _posting_payload("seen-only") | {
            "source": "jobicy",
            "attribution": "Jobicy",
            "url": "https://jobicy.example.test/jobs/seen-only",
            "title": "Platform Engineer",
        }
        seen_only = (await upsert_posting(session, normalize_posting(payload))).id
    for owner, digest in ((user_id, "a" * 64), (other_id, "b" * 64)):
        await _admin(
            url,
            "INSERT INTO posting_observations (user_id, posting_id, digest, canonical_url, "
            "observed_at, observation) VALUES (:user_id, :posting_id, :digest, "
            "'https://jobicy.example.test/jobs/seen-only', now(), "
            """'{"field": "work_mode", "value": "remote"}')""",
            user_id=owner,
            posting_id=seen_only,
            digest=digest,
        )

    export = await _service(tmp_path).export(user_id)

    assert export["account"]["email"] == "export.person@example.test"
    [observation] = export["posting_observations"]
    assert observation["observation"] == {"field": "work_mode", "value": "remote"}
    assert observation["source"] == "jobicy"
    assert observation["attribution"] == "Jobicy"
    assert observation["url"] == "https://jobicy.example.test/jobs/seen-only"

    postings = {item["id"]: item for item in export["postings"]}
    assert set(postings) == {str(acted_on), str(seen_only)}
    exported = [*postings.values()]
    exported += [state["posting"] for state in export["job_actions"]["states"]]
    for item in exported:
        assert set(item) >= _CREDIT
        assert all(item[key] for key in _CREDIT), item
    assert export["meta"]["sections"]["posting_observations"] == 1
