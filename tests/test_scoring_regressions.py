"""Regression tests for robust, diagnosable scoring.

Synthetic fixtures and fake HTTP only. No live provider is contacted and no
real CV is used.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from domain.llm import (
    ModelMessage,
    ModelRequest,
    ModelResponseError,
    OwnKeyClient,
)
from domain.profile import CandidateProfile
from domain.scoring import (
    MalformedScoreOutput,
    build_score_request,
    parse_model_output,
)

POSTING_LINE = "Synthetic posting used only to exercise deterministic scoring."
PROFILE_LINE = "Backend engineer focused on Python services."
SECRET = "sk-or-v1-synthetic-score-key"


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "dimensions": {"skills": 9, "seniority": 8, "location": 10, "compensation": 7},
        "criteria": [{"name": "Python", "met": True, "note": "Matches Python services."}],
        "evidence": [{"source": "posting", "quote": POSTING_LINE}],
        "missing_requirements": ["Kubernetes"],
        "reasoning": "The posting matches the profile skills closely.",
        "tailoring": "Lead with Python service ownership.",
    }
    payload.update(overrides)
    return payload


def _content(**overrides: Any) -> str:
    return json.dumps(_payload(**overrides), separators=(",", ":"))


def _posting_text() -> str:
    return f"Senior Backend Engineer\nAcme Synthetic Systems\nRemote - Synthetic\n{POSTING_LINE}"


def _profile_text() -> str:
    return json.dumps(
        CandidateProfile(summary=PROFILE_LINE).model_dump(mode="json"),
        ensure_ascii=False,
    )


def _parse(content: str) -> Any:
    return parse_model_output(
        content, posting_text=_posting_text(), profile_text=_profile_text()
    )


# ---------------------------------------------------------------------------
# Stored reasoning propagation
# ---------------------------------------------------------------------------


def test_build_score_request_defaults_to_low_for_backward_compat() -> None:
    request = build_score_request(
        CandidateProfile(summary=PROFILE_LINE),
        _posting_row(),
    )
    assert request.reasoning == "low"
    assert request.max_output_tokens == 4096


def test_build_score_request_uses_explicit_reasoning() -> None:
    request = build_score_request(
        CandidateProfile(summary=PROFILE_LINE),
        _posting_row(),
        model="nvidia/nemotron-3-ultra-550b-a55b:free",
        reasoning="high",
    )
    assert request.reasoning == "high"
    assert request.model == "nvidia/nemotron-3-ultra-550b-a55b:free"


def _posting_row() -> Any:

    class _Row:
        title = "Senior Backend Engineer"
        company = "Acme Synthetic Systems"
        location = "Remote - Synthetic"
        description = POSTING_LINE

    return _Row()


# ---------------------------------------------------------------------------
# JSON-mode flag on the score request
# ---------------------------------------------------------------------------


def test_build_score_request_requests_json_object_mode_by_default() -> None:
    request = build_score_request(
        CandidateProfile(summary=PROFILE_LINE),
        _posting_row(),
        reasoning="high",
    )
    assert request.json_object_mode is True


def test_model_request_defaults_to_no_json_mode_for_plain_prompts() -> None:
    request = ModelRequest(
        messages=[ModelMessage(role="user", content="Say hello")]
    )
    assert request.json_object_mode is False


# ---------------------------------------------------------------------------
# Wrapper extraction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        lambda: f"```json\n{_content()}\n```",
        lambda: f"```\n{_content()}\n```",
        lambda: f"Here is the score:\n{_content()}\nHope this helps.",
        lambda: f"Here's your result: {_content()} (end)",
        lambda: f"   \n{_content()}\n   ",
    ],
)
def test_parse_accepts_exactly_one_wrapped_json_object(content: Any) -> None:
    parsed = _parse(content())
    assert parsed.dimensions["skills"] == pytest.approx(9.0)
    assert abs(parsed.model_fit - 85.5) < 1e-6


@pytest.mark.parametrize(
    "content",
    [
        "",
        "   ",
        "no json here",
        "{not json",
        _content()[: len(_content()) // 2],  # truncated: unbalanced braces/invalid
        f"{_content()} {_content()}",  # two objects
        f"```json\n{_content()}\n```\n{_content()}",
        json.dumps([1, 2, 3]),
    ],
)
def test_parse_rejects_empty_multiple_truncated_and_malformed(content: str) -> None:
    with pytest.raises(MalformedScoreOutput):
        _parse(content)


def test_parse_still_rejects_unknown_fields_and_ungrounded_evidence() -> None:
    with pytest.raises(MalformedScoreOutput):
        _parse(_content(extra_field="invented"))
    with pytest.raises(MalformedScoreOutput):
        _parse(
            _content(
                evidence=[{"source": "posting", "quote": "An invented quote."}]
            )
        )


def test_parse_still_rejects_person_worth_language_inside_wrapped_json() -> None:
    wrapped = f"```json\n{_content(reasoning='This candidate is worthless.')}\n```"
    with pytest.raises(MalformedScoreOutput):
        _parse(wrapped)


@pytest.mark.parametrize(
    "content",
    [
        lambda: f"[1,2] {_content()}",
        lambda: f"1,2 {_content()}",
        lambda: f"[1,2]```json\n{_content()}\n```",
        lambda: f"```json\n{_content()}\n``` [1,2]",
        lambda: f"{_content()} {_content()}",
        lambda: f"```json\n{_content()}\n```\n{_content()}",
    ],
)
def test_parse_rejects_structural_or_second_json_value(content: Any) -> None:
    with pytest.raises(MalformedScoreOutput):
        _parse(content())


@pytest.mark.parametrize(
    "content",
    [
        lambda: f"Here is the score:\n{_content()}\nHope this helps.",
        lambda: f"Score evaluation result follows:\n```json\n{_content()}\n```\nDone.",
    ],
)
def test_parse_accepts_harmless_prose_around_one_object(content: Any) -> None:
    parsed = _parse(content())
    assert parsed.dimensions["skills"] == pytest.approx(9.0)


@pytest.mark.parametrize(
    "bad_dimensions",
    [
        {"skills": True, "seniority": 8, "location": 10, "compensation": 7},
        {"skills": "9.5", "seniority": 8, "location": 10, "compensation": 7},
        {"skills": None, "seniority": 8, "location": 10, "compensation": 7},
    ],
)
def test_parse_rejects_wrongly_typed_axes(bad_dimensions: Any) -> None:
    with pytest.raises(MalformedScoreOutput):
        _parse(_content(dimensions=bad_dimensions))


# ---------------------------------------------------------------------------
# OpenRouter payload
# ---------------------------------------------------------------------------


class _RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, payload: dict[str, Any], *, status: int = 200) -> None:
        self._payload = payload
        self._status = status
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raw = await request.aread()
        body = json.loads(raw or b"{}")
        self.requests.append(request)
        self.bodies.append(body)
        return httpx.Response(self._status, json=self._payload, request=request)

    @property
    def calls(self) -> int:
        return len(self.requests)


def _ok_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "gen-synthetic-1",
        "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "OK"},
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
    }
    payload.update(overrides)
    return payload


async def test_own_key_scoring_request_sends_json_object_response_format() -> None:
    transport = _RecordingTransport(_ok_payload())
    client = OwnKeyClient(SECRET, transport=transport)
    request = build_score_request(
        CandidateProfile(summary=PROFILE_LINE),
        _posting_row(),
        model="nvidia/nemotron-3-ultra-550b-a55b:free",
        reasoning="high",
    )
    await client.complete(request)
    assert transport.calls == 1
    body = transport.bodies[0]
    assert body["response_format"] == {"type": "json_object"}
    assert body["reasoning"] == {"effort": "high"}
    assert body["model"] == "nvidia/nemotron-3-ultra-550b-a55b:free"


async def test_own_key_plain_request_omits_response_format() -> None:
    transport = _RecordingTransport(_ok_payload())
    client = OwnKeyClient(SECRET, transport=transport)
    await client.complete(
        ModelRequest(
            messages=[ModelMessage(role="user", content="Reply with OK.")],
            model="nvidia/nemotron-3-ultra-550b-a55b:free",
            reasoning="off",
            max_output_tokens=64,
        )
    )
    assert transport.calls == 1
    assert "response_format" not in transport.bodies[0]
    assert "reasoning" not in transport.bodies[0]


# ---------------------------------------------------------------------------
# Provider error details (sanitized)
# ---------------------------------------------------------------------------


async def test_non200_error_carries_status_code_and_message() -> None:
    transport = _RecordingTransport(
        {"error": {"message": "Model not found for you", "code": "model_not_found"}},
        status=404,
    )
    client = OwnKeyClient(SECRET, transport=transport)
    with pytest.raises(ModelResponseError) as excinfo:
        await client.complete(
            ModelRequest(messages=[ModelMessage(role="user", content="Hi")])
        )
    message = str(excinfo.value)
    assert "404" in message
    assert "Model not found for you" in message
    assert "model_not_found" in message
    assert SECRET not in message


async def test_http200_error_carries_code_and_message() -> None:
    transport = _RecordingTransport(
        {"error": {"message": "Rate limit exceeded", "code": "rate_limit"}}
    )
    client = OwnKeyClient(SECRET, transport=transport)
    with pytest.raises(ModelResponseError) as excinfo:
        await client.complete(
            ModelRequest(messages=[ModelMessage(role="user", content="Hi")])
        )
    message = str(excinfo.value)
    assert "Rate limit exceeded" in message
    assert "rate_limit" in message
    assert SECRET not in message


async def test_http200_error_with_string_body_is_reported() -> None:
    transport = _RecordingTransport({"error": "upstream exploded"})
    client = OwnKeyClient(SECRET, transport=transport)
    with pytest.raises(ModelResponseError) as excinfo:
        await client.complete(
            ModelRequest(messages=[ModelMessage(role="user", content="Hi")])
        )
    assert "upstream exploded" in str(excinfo.value)
    assert SECRET not in str(excinfo.value)


async def test_provider_error_message_is_bounded_and_redacts_secrets() -> None:
    long_message = ("A" * 2000) + f" {SECRET} Bearer {SECRET}"
    transport = _RecordingTransport(
        {"error": {"message": long_message, "code": "bad"}}, status=500
    )
    client = OwnKeyClient(SECRET, transport=transport)
    with pytest.raises(ModelResponseError) as excinfo:
        await client.complete(
            ModelRequest(messages=[ModelMessage(role="user", content="Hi")])
        )
    message = str(excinfo.value)
    assert SECRET not in message
    assert len(message) <= 300
    assert "Bearer " not in message


async def test_provider_error_assembled_detail_respects_one_final_bound() -> None:
    transport = _RecordingTransport(
        {
            "error": {
                "message": "M" * 5000,
                "code": "C" * 5000,
            }
        },
        status=503,
    )
    client = OwnKeyClient(SECRET, transport=transport)
    with pytest.raises(ModelResponseError) as excinfo:
        await client.complete(
            ModelRequest(messages=[ModelMessage(role="user", content="Hi")])
        )
    message = str(excinfo.value)
    assert SECRET not in message
    assert len(message) <= 300
    assert "503" in message


async def test_truncation_remains_distinguishable_from_error_details() -> None:
    transport = _RecordingTransport(
        {
            "choices": [
                {
                    "finish_reason": "length",
                    "message": {"role": "assistant", "content": "partial"},
                }
            ]
        }
    )
    client = OwnKeyClient(SECRET, transport=transport)
    with pytest.raises(ModelResponseError) as excinfo:
        await client.complete(
            ModelRequest(messages=[ModelMessage(role="user", content="Hi")])
        )
    assert "truncated" in str(excinfo.value)


async def test_malformed_json_error_remains_distinguishable() -> None:
    def responder(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"not json", headers={"content-type": "application/json"}, request=request
        )

    class _T(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return responder(request)

    client = OwnKeyClient(SECRET, transport=_T())
    with pytest.raises(ModelResponseError) as excinfo:
        await client.complete(
            ModelRequest(messages=[ModelMessage(role="user", content="Hi")])
        )
    assert "invalid" in str(excinfo.value)
    assert SECRET not in str(excinfo.value)
