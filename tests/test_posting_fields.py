from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.routes.posting_fields import router as posting_fields_router
from app.tables.identity import User
from app.tables.jobs import upsert_posting
from domain.jobs import normalize_posting
from domain.llm import DEFAULT_OWN_KEY_MODEL, LlmSettingsPatch, LlmSettingsStore
from domain.posting_fields import (
    FIELD_NAMES,
    MalformedStructureOutput,
    apply_model_output,
    apply_overrides,
    extract_fields,
    posting_fields_text,
    validate_overrides,
)
from domain.scoring import posting_text
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import jobs_database as jobs_database

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)


def _posting_text(**overrides: Any) -> str:
    payload = _posting_payload(**overrides)
    return posting_text(normalize_posting(payload))


def _posting_payload(
    *,
    source_job_id: str = "fields-1",
    title: str = "Senior Backend Engineer",
    company: str = "Acme Synthetic Systems",
    location: str | None = None,
    work_type: str | None = "remote",
    description: str = (
        "We are hiring a backend engineer. Python and PostgreSQL experience required. "
        "Remote work is supported. Base salary USD 120,000 - 150,000 per year."
    ),
) -> dict[str, Any]:
    stamp = datetime(2026, 12, 8, 9, tzinfo=UTC)
    return {
        "source": "greenhouse",
        "source_job_id": source_job_id,
        "url": f"https://boards.example.test/synthetic/{source_job_id}",
        "title": title,
        "company": company,
        "location": location,
        "work_type": work_type,
        "description": description,
        "attribution": "Synthetic feed",
        "posted_at": stamp,
        "collected_at": stamp,
        "first_seen_at": stamp,
        "last_seen_at": stamp,
    }


def _assert_grounded(fields: dict[str, Any], text: str) -> None:
    for name, field in fields.items():
        for evidence in field.evidence:
            assert text[evidence.start : evidence.end] == evidence.quote, name
            assert evidence.quote in text, name


# ---------------------------------------------------------------------------
# Deterministic extraction and grounding
# ---------------------------------------------------------------------------


def test_every_emitted_value_is_a_verbatim_slice_and_absent_fields_stay_null() -> None:
    payload = _posting_payload()
    posting = normalize_posting(payload)
    text = posting_text(posting)
    fields = extract_fields(posting)

    assert set(fields) == {*FIELD_NAMES, "requirements"}
    _assert_grounded(fields, text)

    assert fields["role_title"].value == "Senior Backend Engineer"
    assert fields["role_title"].evidence[0].quote == "Senior Backend Engineer"
    assert fields["company_title"].value == "Acme Synthetic Systems"
    assert fields["work_type"].value == "remote"
    assert fields["work_type"].evidence[0].quote == "Remote"
    assert fields["salary_min"].value == 120000.0
    assert fields["salary_max"].value == 150000.0
    assert fields["salary_currency"].value == "USD"
    assert set(fields["keywords_extracted"].value or []) == {"Python", "PostgreSQL"}
    assert fields["keywords_extracted"].value == ["Python", "PostgreSQL"]
    assert any("Python" in item for item in fields["requirements"].value or [])
    # The posting names no location, so no value may be invented for it.
    assert fields["role_location"].value is None
    assert fields["role_location"].evidence == []


def test_salary_work_type_and_currency_normalization_rules() -> None:
    posting = normalize_posting(
        _posting_payload(
            source_job_id="fields-2",
            work_type="hybrid",
            description=(
                "Hybrid role in the Berlin office. Compensation from usd 90k to usd 110k "
                "annually. Salary is positive."
            ),
        )
    )
    fields = extract_fields(posting)
    _assert_grounded(fields, posting_fields_text(posting))

    assert fields["work_type"].value == "hybrid"
    assert fields["salary_currency"].value == "USD"
    assert fields["salary_min"].value == 90000.0
    assert fields["salary_max"].value == 110000.0
    assert fields["salary_min"].value < fields["salary_max"].value

    onsite = extract_fields(
        normalize_posting(
            _posting_payload(
                source_job_id="fields-3",
                work_type=None,
                description="This is an on-site role at our office. No salary is listed.",
            )
        )
    )
    assert onsite["work_type"].value == "onsite"
    assert onsite["salary_min"].value is None
    assert onsite["salary_currency"].value is None

    descending = extract_fields(
        normalize_posting(
            _posting_payload(
                source_job_id="fields-4",
                work_type=None,
                description="Pay range EUR 150,000 - 120,000 per year.",
            )
        )
    )
    assert descending["salary_min"].value == 120000.0
    assert descending["salary_max"].value == 150000.0
    assert descending["salary_currency"].value == "EUR"


def test_salary_without_a_currency_is_not_emitted() -> None:
    fields = extract_fields(
        normalize_posting(
            _posting_payload(
                source_job_id="fields-5",
                work_type=None,
                description="Compensation 120,000 - 150,000 annually.",
            )
        )
    )
    assert fields["salary_min"].value is None
    assert fields["salary_max"].value is None
    assert fields["salary_currency"].value is None


# ---------------------------------------------------------------------------
# Model output is never trusted: every value is re-grounded
# ---------------------------------------------------------------------------


def test_invented_model_values_become_unknown_and_grounded_values_survive() -> None:
    posting = normalize_posting(_posting_payload(source_job_id="fields-6"))
    text = posting_text(posting)
    base = extract_fields(posting)
    content = json.dumps(
        {
            "fields": {
                "role_title": {
                    "value": "Senior Backend Engineer",
                    "quote": "Senior Backend Engineer",
                },
                "role_location": {"value": "Narnia", "quote": "Narnia"},
                "salary_currency": {"value": "XYZ", "quote": "XYZ"},
                "salary_min": {"value": 999999, "quote": "999,999"},
                "keywords_extracted": [
                    {"value": "Python", "quote": "Python"},
                    {"value": "COBOL", "quote": "COBOL"},
                ],
            }
        }
    )
    merged, rejected = apply_model_output(base, content, text)

    for name, field in merged.items():
        for evidence in field.evidence:
            assert text[evidence.start : evidence.end] == evidence.quote, name
    assert merged["role_location"].value is None
    assert merged["salary_currency"].value == "USD"
    assert merged["salary_min"].value == 120000.0
    assert merged["keywords_extracted"].value == ["Python"]
    assert {"role_location", "salary_min", "keywords_extracted"} <= set(rejected)


def test_model_output_must_be_one_strict_json_object() -> None:
    posting = normalize_posting(_posting_payload(source_job_id="fields-7"))
    base = extract_fields(posting)
    for content in ("```json\n{}\n```", "not json", "[]"):
        with pytest.raises(MalformedStructureOutput):
            apply_model_output(base, content, posting_text(posting))


# ---------------------------------------------------------------------------
# Overrides
# ---------------------------------------------------------------------------


def test_user_override_wins_and_is_validated() -> None:
    posting = normalize_posting(_posting_payload(source_job_id="fields-8"))
    base = extract_fields(posting)
    overridden = apply_overrides(
        base,
        {"role_location": "Tel Aviv, IL", "salary_currency": "usd"},
    )
    assert overridden["role_location"].value == "Tel Aviv, IL"
    assert overridden["role_location"].source == "override"
    assert overridden["role_location"].evidence == []
    assert overridden["salary_currency"].value == "USD"

    assert validate_overrides({"role_location": "Berlin"}, base) == {
        "role_location": "Berlin"
    }
    with pytest.raises(ValueError):
        validate_overrides({"work_type": "teleport"}, base)
    with pytest.raises(ValueError):
        validate_overrides({"salary_currency": "US"}, base)
    with pytest.raises(ValueError):
        validate_overrides({"salary_min": -5}, base)
    with pytest.raises(ValueError):
        validate_overrides({"salary_min": 200000}, base)
    with pytest.raises(ValueError):
        validate_overrides({"role_title": "   "}, base)


# ---------------------------------------------------------------------------
# Route: structure a stored posting by id
# ---------------------------------------------------------------------------


async def _create_user() -> UUID:
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


async def _seed(payload: dict[str, Any]) -> UUID:
    async with session_scope() as session:
        row = await upsert_posting(session, normalize_posting(payload))
        return row.id


async def _verifier(request: Any, session: Any) -> User | None:
    raw = request.headers.get("x-test-user")
    if not raw:
        return None
    return await session.get(User, UUID(raw))


def _app(database_url: str, data_dir: Path) -> Any:
    app = create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-fields",
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )
    app.include_router(posting_fields_router)
    return app


def _own_key_settings(data_dir: Path, user_id: UUID) -> None:
    LlmSettingsStore(data_dir).write(
        user_id,
        LlmSettingsPatch(
            provider="own_key",
            api_key="sk-or-v1-synthetic-fields-key",
            model=DEFAULT_OWN_KEY_MODEL,
        ),
    )


class _Transport(httpx.AsyncBaseTransport):
    def __init__(self, content: str) -> None:
        self.content = content
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        payload = {
            "model": DEFAULT_OWN_KEY_MODEL,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": self.content},
                }
            ],
            "usage": {"prompt_tokens": 61, "completion_tokens": 9, "total_tokens": 70},
        }
        return httpx.Response(200, json=payload, request=request)

    @property
    def calls(self) -> int:
        return len(self.requests)


MODEL_CONTENT = json.dumps(
    {
        "fields": {
            "role_location": {"value": "Atlantis", "quote": "Atlantis"},
            "role_title": {
                "value": "Senior Backend Engineer",
                "quote": "Senior Backend Engineer",
            },
        }
    }
)


async def test_route_structures_reruns_and_keeps_overrides(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed(_posting_payload(source_job_id="fields-route-1"))
    data_dir = tmp_path / "users"
    _own_key_settings(data_dir, user_id)
    transport = _Transport(MODEL_CONTENT)
    app = _app(jobs_database, data_dir)
    app.state.llm_transport = transport
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        first = await client.post(f"/api/jobs/{posting_id}/posting-fields")
        assert first.status_code == 200, first.text
        payload = first.json()
        assert payload["posting_id"] == str(posting_id)
        assert payload["model"] == DEFAULT_OWN_KEY_MODEL
        assert payload["provider"] == "own_key"
        assert payload["usage"]["total_tokens"] == 70
        assert payload["model_error"] is None
        assert "role_location" in payload["absent"]
        assert "role_location" not in payload["evidenced"]
        assert {"role_title", "company_title", "work_type", "salary_min"} <= set(
            payload["evidenced"]
        )
        assert payload["fields"]["role_location"]["value"] is None
        assert payload["fields"]["role_title"]["evidence"][0]["quote"] == (
            "Senior Backend Engineer"
        )
        assert transport.calls == 1
        # Every model request carries only the posting text, never a profile.
        body = json.loads(transport.requests[0].content)
        sent = "\n".join(item["content"] for item in body["messages"])
        assert "PROFILE" not in sent

        # Process-once: an unchanged posting is served from the stored result.
        again = await client.post(f"/api/jobs/{posting_id}/posting-fields")
        assert again.status_code == 200
        assert transport.calls == 1
        assert again.json()["rerun"] is False

        override = await client.put(
            f"/api/jobs/{posting_id}/posting-fields/overrides",
            json={"role_location": "Tel Aviv, IL"},
        )
        assert override.status_code == 200, override.text
        assert override.json()["fields"]["role_location"]["value"] == "Tel Aviv, IL"
        assert override.json()["fields"]["role_location"]["source"] == "override"

        forced = await client.post(
            f"/api/jobs/{posting_id}/posting-fields", params={"force": "true"}
        )
        assert forced.status_code == 200, forced.text
        assert forced.json()["rerun"] is True
        assert transport.calls == 2
        # A user correction survives a rerun.
        assert forced.json()["fields"]["role_location"]["value"] == "Tel Aviv, IL"

        cleared = await client.delete(
            f"/api/jobs/{posting_id}/posting-fields/overrides"
        )
        assert cleared.status_code == 200
        assert cleared.json()["fields"]["role_location"]["value"] is None

        invalid = await client.put(
            f"/api/jobs/{posting_id}/posting-fields/overrides",
            json={"work_type": "teleport"},
        )
        assert invalid.status_code == 422

        unknown = await client.post(
            f"/api/jobs/{UUID(int=1234)}/posting-fields"
        )
        assert unknown.status_code == 404


async def test_route_without_a_model_uses_grounded_extraction_only(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed(_posting_payload(source_job_id="fields-route-2"))
    data_dir = tmp_path / "users"
    transport = _Transport(MODEL_CONTENT)
    app = _app(jobs_database, data_dir)
    app.state.llm_transport = transport
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(f"/api/jobs/{posting_id}/posting-fields")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["provider"] == "none"
    assert payload["model"] is None
    assert payload["usage"]["total_tokens"] is None
    assert transport.calls == 0
    assert payload["fields"]["salary_currency"]["value"] == "USD"
    assert payload["fields"]["role_location"]["value"] is None


class _RaisingTransport(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("synthetic refusal", request=request)


async def test_route_contains_a_model_failure_without_fabricating_values(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed(_posting_payload(source_job_id="fields-route-3"))
    data_dir = tmp_path / "users"
    _own_key_settings(data_dir, user_id)
    app = _app(jobs_database, data_dir)
    app.state.llm_transport = _RaisingTransport()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    ) as client:
        response = await client.post(f"/api/jobs/{posting_id}/posting-fields")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["model_error"]
    assert payload["fields"]["role_title"]["value"] == "Senior Backend Engineer"
    assert payload["fields"]["role_location"]["value"] is None

