"""Remote demo MCP: read-only synthetic postings, demo mode only.

The demo MCP exposes exactly three read-only tools over a single POST
endpoint. Every tool selects only ``demo-seed`` rows from the shared
``job_postings`` corpus — never a real source, never a user identity, never
a provider, network, or write call. The endpoint is registered only when
``Settings.demo_mode`` is true; in default/lite mode it answers 404.

Tool-level tests run against a fake SQLAlchemy session (no database, no
network). The HTTP tests reuse the ``identity_database`` Postgres fixture
only to prove the FastAPI route wiring: present in demo mode, absent
otherwise, bounded body, no user auth fallback.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from app.config import DEFAULT_DATABASE_URL, Settings
from app.db import close_database, configure_database
from app.demo import DEMO_SEED_SOURCE
from app.main import create_app
from test_identity_db import identity_database as identity_database  # noqa: F401
from test_identity_db import postgres_database as postgres_database  # noqa: F401

SECRET = "demo-mcp-test-secret-" + "e" * 32
SEED_ID = UUID("12345678-1234-5678-1234-567812345678")


def _fake_row(job_id: UUID, source: str, collected: str = "2026-12-08T09:00:00+00:00") -> dict:
    return {
        "id": str(job_id),
        "title": "Synthetic Demo Engineer",
        "company": "Acme Synthetic Systems",
        "location": "Remote - Synthetic",
        "work_type": "remote",
        "source": source,
        "url": "https://boards.example.test/demo/syn-demo-001",
        "attribution": "Demo synthetic seed",
        "description": "Synthetic public posting used only to seed the demo.",
        "salary_min": Decimal("100000.00"),
        "salary_max": Decimal("120000.00"),
        "salary_currency": "USD",
        "salary_period": "year",
        "keywords": ["python"],
        "posted_at": datetime(2026, 11, 20, 9, tzinfo=UTC),
        "collected_at": datetime.fromisoformat(collected),
    }


class _FakeResult:
    def __init__(self, rows: list[dict], total: int) -> None:
        self._rows = rows
        self._total = total
        self.params: dict[str, Any] = {}

    def scalar_one(self) -> int:
        return self._total

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)


class _FakeMappings:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def all(self) -> list[dict]:
        return self._rows

    def first(self) -> dict | None:
        return self._rows[0] if self._rows else None


class _FakeSession:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, dict]] = []

    async def execute(self, statement: Any, params: dict | None = None) -> _FakeResult:
        sql = str(statement)
        self.calls.append((sql, params or {}))
        if "COUNT(*)" in sql:
            return _FakeResult([], len(self.rows))
        if "AND id = " in sql or "id = CAST" in sql:
            job_id = str((params or {}).get("job_id"))
            rows = [row for row in self.rows if str(row["id"]) == job_id]
            return _FakeResult(rows, len(rows))
        limit = int((params or {}).get("limit", len(self.rows)))
        offset = int((params or {}).get("offset", 0))
        return _FakeResult(self.rows[offset : offset + limit], len(self.rows))


class _FakeSessions:
    """Async-context-manager factory standing in for ``session_scope``."""

    def __init__(self, rows: list[dict]) -> None:
        self.session = _FakeSession(rows)

    def __call__(self) -> _FakeSessions:
        return self

    async def __aenter__(self) -> _FakeSession:
        return self.session

    async def __aexit__(self, *exc: Any) -> None:
        return None


def _context(rows: list[dict]):
    from mcp.demo import McpContext

    return McpContext(sessions=_FakeSessions(rows))


async def _call(context, name: object, arguments: object):
    from mcp.demo import call_tool

    return await call_tool(context, name, arguments)


async def _message(context, method: str, params: dict | None = None, identifier: Any = 1):
    from mcp.demo import handle_demo_message

    return await handle_demo_message(
        context, {"jsonrpc": "2.0", "id": identifier, "method": method, "params": params or {}}
    )


# ---------------------------------------------------------------------------
# Tool surface: exactly three read-only tools, nothing else
# ---------------------------------------------------------------------------


def test_demo_tools_are_read_only():
    from mcp.demo import TOOL_DEFINITIONS

    assert {t["name"] for t in TOOL_DEFINITIONS} == {
        "demo_status",
        "list_demo_jobs",
        "get_demo_job",
    }
    for tool in TOOL_DEFINITIONS:
        assert tool["inputSchema"]["additionalProperties"] is False


def test_demo_module_has_no_user_provider_or_write_surface():
    """The demo module must not reach user identity, secrets, or the network."""

    text = Path("mcp/demo.py").read_text(encoding="utf-8")
    for banned in (
        "get_or_create_owner",
        "current_user",
        "os.environ",
        "httpx",
        "urllib",
        "requests",
        "SettingsStore",
        "ProfileStore",
        "BillingConfig",
        "DiscoveryService",
        "subprocess",
    ):
        assert banned not in text, banned
    assert "DEMO_SEED_SOURCE" in text
    assert "demo_mode" not in text  # the mode gate lives at route registration


async def test_demo_status_reports_demo_mode_and_seed_count():
    context = _context([_fake_row(SEED_ID, DEMO_SEED_SOURCE)])
    result = await _call(context, "demo_status", {})
    assert result["mode"] == "demo"
    assert result["source"] == DEMO_SEED_SOURCE
    assert result["jobs"] == 1
    assert result["read_only"] is True


async def test_demo_list_returns_only_seed_rows_with_bounds():
    rows = [_fake_row(uuid4(), DEMO_SEED_SOURCE) for _ in range(3)]
    context = _context(rows)
    page = await _call(context, "list_demo_jobs", {"page": 1, "limit": 2})
    assert page["total"] == 3
    assert page["pages"] == 2
    assert len(page["jobs"]) == 2
    assert all(job["source"] == DEMO_SEED_SOURCE for job in page["jobs"])
    assert page["jobs"][0]["title"] == "Synthetic Demo Engineer"

    last = await _call(context, "list_demo_jobs", {"page": 2, "limit": 2})
    assert len(last["jobs"]) == 1

    # The SQL itself filters on the demo seed source, never on a user id.
    for sql, params in context.sessions.session.calls:
        if "FROM job_postings" in sql:
            assert params.get("source") == DEMO_SEED_SOURCE
            assert "current_user" not in sql


async def test_demo_get_returns_full_posting_and_description():
    context = _context([_fake_row(SEED_ID, DEMO_SEED_SOURCE)])
    job = await _call(context, "get_demo_job", {"job_id": str(SEED_ID)})
    assert job["id"] == str(SEED_ID)
    assert job["description"].startswith("Synthetic public posting")
    assert job["salary"]["currency"] == "USD"
    assert job["salary"]["min"] == 100000.0


async def test_demo_invalid_ids_are_explicit():
    from mcp.demo import ToolError

    context = _context([_fake_row(SEED_ID, DEMO_SEED_SOURCE)])
    with pytest.raises(ToolError) as malformed:
        await _call(context, "get_demo_job", {"job_id": "not-a-uuid"})
    assert malformed.value.code == "invalid_params"

    with pytest.raises(ToolError) as missing:
        await _call(context, "get_demo_job", {"job_id": str(uuid4())})
    assert missing.value.code == "job_not_found"


async def test_demo_rejects_non_seed_and_unknown_tools():
    from mcp.demo import UnknownTool

    context = _context([_fake_row(SEED_ID, "greenhouse")])
    # The fake session does not apply the source filter; the real query does.
    # The SQL assertion proves the filter is bound, and the HTTP test against
    # a real database proves a non-demo row is never returned.
    await _call(context, "get_demo_job", {"job_id": str(SEED_ID)})
    row_params = [
        params
        for sql, params in context.sessions.session.calls
        if "FROM job_postings" in sql and "COUNT" not in sql
    ]
    assert row_params and row_params[0].get("source") == DEMO_SEED_SOURCE

    with pytest.raises(UnknownTool) as unknown:
        await _call(context, "read_settings", {})
    assert unknown.value.code == "unknown_tool"


async def test_demo_rejects_unbounded_or_invalid_page_arguments():
    from mcp.demo import ToolError

    context = _context([_fake_row(SEED_ID, DEMO_SEED_SOURCE)])
    for arguments in (
        {"page": 0},
        {"page": -1},
        {"limit": 0},
        {"limit": 51},
        {"limit": 500},
        {"page": 1, "limit": 2, "extra": True},
        {"job_id": str(SEED_ID), "unexpected": 1},
    ):
        with pytest.raises(ToolError) as rejected:
            await _call(context, "list_demo_jobs", arguments)
        assert rejected.value.code == "invalid_params", arguments


async def test_demo_protocol_errors_are_explicit():
    context = _context([])

    unknown = await _message(context, "nope", identifier=2)
    assert unknown is not None
    assert unknown["error"]["code"] == -32601

    bad_call = await _message(context, "tools/call", {"name": "nope"}, identifier=3)
    assert bad_call is not None
    assert bad_call["result"]["isError"] is True

    initialized = await _message(context, "initialize", identifier=1)
    assert initialized is not None
    assert initialized["result"]["serverInfo"]["name"] == "hireex-demo"

    listed = await _message(context, "tools/list", identifier=1)
    assert listed is not None
    assert {tool["name"] for tool in listed["result"]["tools"]} == {
        "demo_status",
        "list_demo_jobs",
        "get_demo_job",
    }


# ---------------------------------------------------------------------------
# HTTP route: demo mode only, POST only, bounded body, no user fallback
# ---------------------------------------------------------------------------


def _demo_settings(tmp_path: Path) -> Settings:
    seed = tmp_path / "seed"
    seed.mkdir(parents=True, exist_ok=True)
    (seed / "jobs.json").write_text(
        json.dumps(
            [
                {
                    "synthetic": True,
                    "source": "greenhouse",
                    "source_job_id": "syn-demo-001",
                    "url": "https://boards.example.test/demo/syn-demo-001",
                    "title": "Synthetic Demo Engineer",
                    "company": "Acme Synthetic Systems",
                    "location": "Remote - Synthetic",
                    "work_type": "remote",
                    "description": "Synthetic public posting used only to seed the demo.",
                    "attribution": "Synthetic demo feed",
                    "posted_at": "2026-11-20T09:00:00Z",
                    "collected_at": "2026-12-08T09:00:00Z",
                    "first_seen_at": "2026-12-08T09:00:00Z",
                    "last_seen_at": "2026-12-08T09:00:00Z",
                }
            ]
        ),
        encoding="utf-8",
    )
    return Settings(
        database_url=DEFAULT_DATABASE_URL,
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("demo.hireex.ai",),
        jwt_secret=SECRET,
        data_dir=tmp_path / "data",
        demo_mode=True,
        demo_seed=seed,
    )


def _default_settings(tmp_path: Path) -> Settings:
    return Settings(
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("hireex.ai",),
        jwt_secret=SECRET,
        data_dir=tmp_path / "data",
    )


def _client(app, host: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=f"https://{host}")


async def test_demo_mcp_endpoint_absent_in_default_mode(tmp_path: Path):
    app = create_app(_default_settings(tmp_path), require_web=False)
    async with _client(app, "hireex.ai") as client:
        response = await client.post(
            "/mcp/demo",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
    assert response.status_code == 404


async def test_demo_mcp_endpoint_present_only_in_demo_mode(tmp_path: Path):
    app = create_app(_demo_settings(tmp_path), require_web=False)
    async with _client(app, "demo.hireex.ai") as client:
        initialized = await client.post(
            "/mcp/demo",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        assert initialized.status_code == 200
        assert initialized.json()["result"]["serverInfo"]["name"] == "hireex-demo"

        listed = await client.post(
            "/mcp/demo",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        )
        assert {t["name"] for t in listed.json()["result"]["tools"]} == {
            "demo_status",
            "list_demo_jobs",
            "get_demo_job",
        }

        get = await client.get("/mcp/demo")
        assert get.status_code == 405

        # Unknown tool: explicit MCP isError, never a traceback or fallback.
        unknown = await client.post(
            "/mcp/demo",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "read_settings", "arguments": {}},
            },
        )
        assert unknown.status_code == 200
        assert unknown.json()["result"]["isError"] is True


async def test_demo_mcp_modern_discovery_and_inline_listing(tmp_path: Path):
    from mcp.protocol import CAPABILITIES_KEY, MODERN_VERSION, VERSION_KEY

    app = create_app(_demo_settings(tmp_path), require_web=False)

    def message(method: str, **params: Any) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": {
                "_meta": {VERSION_KEY: MODERN_VERSION, CAPABILITIES_KEY: {}},
                **params,
            },
        }

    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MODERN_VERSION,
    }
    async with _client(app, "demo.hireex.ai") as client:
        for method in ("tools/list", "server/discover"):
            response = await client.post(
                "/mcp/demo",
                json=message(method),
                headers={
                    **headers,
                    "Mcp-Method": method,
                },
            )
            assert response.status_code == 200
            result = response.json()["result"]
            assert result["resultType"] == "complete"
            assert result["ttlMs"] == 0 and result["cacheScope"] == "private"
            assert "Mcp-Session-Id" not in response.headers
            if method == "tools/list":
                assert {tool["name"] for tool in result["tools"]} == {
                    "demo_status",
                    "list_demo_jobs",
                    "get_demo_job",
                }
        missing = await client.post("/mcp/demo", json=message("tools/list"), headers=headers)
        assert missing.status_code == 400 and missing.json()["error"]["code"] == -32020
        ping = await client.post(
            "/mcp/demo", json=message("ping"), headers={**headers, "Mcp-Method": "ping"}
        )
        assert ping.status_code == 404 and ping.json()["error"]["code"] == -32601
        notified = await client.post(
            "/mcp/demo", json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        assert notified.status_code == 202 and notified.content == b""


async def test_demo_mcp_rejects_oversized_body(tmp_path: Path):
    from mcp.demo import DEMO_MAX_BODY_BYTES

    app = create_app(_demo_settings(tmp_path), require_web=False)
    async with _client(app, "demo.hireex.ai") as client:
        response = await client.post("/mcp/demo", content=b"x" * (DEMO_MAX_BODY_BYTES + 1))
    assert response.status_code == 413


async def test_demo_mcp_over_http_reads_only_seed_postings(identity_database: str, tmp_path: Path):
    """Real route + real SQLAlchemy session, no user identity involved.

    Inserts one ``demo-seed`` posting and one ``greenhouse`` posting
    through the narrow definer upsert, then proves the HTTP MCP surface
    only ever returns the synthetic row.
    """

    from app.tables.jobs import upsert_posting
    from domain.jobs import JobPosting

    await close_database()
    configure_database(identity_database, runtime_role="hireex_app")
    try:
        from app.db import session_scope

        base = {
            "url": "https://boards.example.test/demo/syn-http-001",
            "title": "Synthetic Demo Engineer",
            "company": "Acme Synthetic Systems",
            "location": "Remote - Synthetic",
            "work_type": "remote",
            "description": "Synthetic public posting used only to seed the demo.",
            "attribution": "Demo synthetic seed",
            "collected_at": "2026-12-08T09:00:00Z",
            "first_seen_at": "2026-12-08T09:00:00Z",
            "last_seen_at": "2026-12-08T09:00:00Z",
        }
        async with session_scope() as session:
            seed_row = await upsert_posting(
                session,
                JobPosting.model_validate(
                    {**base, "source": DEMO_SEED_SOURCE, "source_job_id": "syn-http-001"}
                ),
            )
            await upsert_posting(
                session,
                JobPosting.model_validate(
                    {
                        **base,
                        "source": "greenhouse",
                        "source_job_id": "real-http-001",
                        "url": "https://boards.example.test/real/real-http-001",
                    }
                ),
            )

        app = create_app(_demo_settings(tmp_path), require_web=False)
        async with _client(app, "demo.hireex.ai") as client:
            status = await client.post(
                "/mcp/demo",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "demo_status", "arguments": {}},
                },
            )
            status_payload = json.loads(status.json()["result"]["content"][0]["text"])
            assert status_payload["jobs"] == 1
            assert status_payload["source"] == DEMO_SEED_SOURCE

            listed = await client.post(
                "/mcp/demo",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "list_demo_jobs", "arguments": {"limit": 50}},
                },
            )
            list_payload = json.loads(listed.json()["result"]["content"][0]["text"])
            assert [job["source"] for job in list_payload["jobs"]] == [DEMO_SEED_SOURCE]

            fetched = await client.post(
                "/mcp/demo",
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "get_demo_job",
                        "arguments": {"job_id": str(seed_row.id)},
                    },
                },
            )
            job_payload = json.loads(fetched.json()["result"]["content"][0]["text"])
            assert job_payload["title"] == "Synthetic Demo Engineer"

            missing = await client.post(
                "/mcp/demo",
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "get_demo_job", "arguments": {"job_id": str(uuid4())}},
                },
            )
            assert missing.json()["result"]["isError"] is True
    finally:
        await close_database()


def _replay(scenario: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "scripts/duet_demo_replay.py", "--scenario", scenario],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_duet_replay_without_a_verified_connector_offers_static_alternative():
    result = _replay("unavailable")
    assert result.returncode == 0, result.stderr
    assert "Demo unavailable" in result.stdout
    assert "Static alternative: docs/duet-demo.md" in result.stdout


def test_duet_replay_labels_a_read_job_as_synthetic():
    result = _replay("synthetic")
    assert result.returncode == 0, result.stderr
    assert f"SYNTHETIC: Synthetic Demo Engineer ({SEED_ID})" in result.stdout
    assert "Protocol: " in result.stdout


def test_duet_replay_stops_for_a_non_demo_source():
    result = _replay("non-demo-source")
    assert result.returncode == 2
    assert result.stdout == "STOP: non-demo source\n"


def test_duet_replay_stops_for_a_fourth_tool():
    result = _replay("fourth-tool")
    assert result.returncode == 2
    assert result.stdout == "STOP: unexpected tool surface\n"


def test_duet_replay_reports_empty_demo():
    result = _replay("empty")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Empty demo\n"
