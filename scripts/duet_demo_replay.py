"""Replay the synthetic demo MCP contract without a connector or network."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from mcp.demo import McpContext, handle_demo_message

from app.demo import DEMO_SEED_SOURCE

JOB_ID = UUID("12345678-1234-5678-1234-567812345678")
TOOLS = {"demo_status", "list_demo_jobs", "get_demo_job"}


class ReplayRejected(ValueError):
    pass


def _job(source: str) -> dict[str, Any]:
    return {
        "id": str(JOB_ID),
        "title": "Synthetic Demo Engineer",
        "company": "Acme Synthetic Systems",
        "location": "Remote - Synthetic",
        "work_type": "remote",
        "source": source,
        "url": "https://boards.example.test/demo/syn-demo-001",
        "attribution": "Demo synthetic seed",
        "description": "Synthetic public posting used only for the offline replay.",
        "salary_min": Decimal("100000.00"),
        "salary_max": Decimal("120000.00"),
        "salary_currency": "USD",
        "salary_period": "year",
        "keywords": ["python"],
        "posted_at": datetime(2026, 11, 20, 9, tzinfo=UTC),
        "collected_at": datetime(2026, 12, 8, 9, tzinfo=UTC),
    }


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def scalar_one(self) -> int:
        return len(self.rows)

    def mappings(self) -> _Result:
        return self

    def all(self) -> list[dict[str, Any]]:
        return self.rows

    def first(self) -> dict[str, Any] | None:
        return self.rows[0] if self.rows else None


class _Session:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _Result:
        params = params or {}
        if "COUNT(*)" in str(statement):
            return _Result(self.rows)
        if "AND id = " in str(statement):
            return _Result([row for row in self.rows if row["id"] == params.get("job_id")])
        offset = params.get("offset", 0)
        limit = params.get("limit", len(self.rows))
        return _Result(self.rows[offset : offset + limit])


class _Sessions:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def __call__(self) -> _Sessions:
        return self

    async def __aenter__(self) -> _Session:
        return _Session(self.rows)

    async def __aexit__(self, *args: Any) -> None:
        return None


async def _message(
    context: McpContext, identifier: int, method: str, params: dict | None = None
) -> dict:
    response = await handle_demo_message(
        context,
        {"jsonrpc": "2.0", "id": identifier, "method": method, "params": params or {}},
    )
    if response is None or "error" in response:
        raise ReplayRejected("protocol response")
    result = response["result"]
    if result.get("isError"):
        raise ReplayRejected("tool response")
    return result


def _content(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


async def replay(scenario: str) -> list[str]:
    if scenario == "unavailable":
        return ["Demo unavailable", "Static alternative: docs/duet-demo.md"]

    source = "greenhouse" if scenario == "non-demo-source" else DEMO_SEED_SOURCE
    rows = [] if scenario == "empty" else [_job(source)]
    context = McpContext(sessions=_Sessions(rows))

    initialized = await _message(context, 1, "initialize")
    listed = await _message(context, 2, "tools/list")
    tools = list(listed["tools"])
    if scenario == "fourth-tool":
        tools.append({"name": "read_settings", "inputSchema": {"type": "object"}})
    if {tool["name"] for tool in tools} != TOOLS or len(tools) != 3:
        raise ReplayRejected("unexpected tool surface")

    if scenario == "empty":
        page = _content(
            await _message(context, 3, "tools/call", {"name": "list_demo_jobs", "arguments": {}})
        )
        if page["total"] == 0 and page["jobs"] == []:
            return ["Empty demo"]
        raise ReplayRejected("empty demo response")

    await _message(context, 3, "tools/call", {"name": "demo_status", "arguments": {}})
    page = _content(
        await _message(
            context,
            4,
            "tools/call",
            {"name": "list_demo_jobs", "arguments": {"page": 1, "limit": 1}},
        )
    )
    job_id = page["jobs"][0]["id"]
    job = _content(
        await _message(
            context, 5, "tools/call", {"name": "get_demo_job", "arguments": {"job_id": job_id}}
        )
    )
    if job["source"] != DEMO_SEED_SOURCE or job["synthetic"] is not True:
        raise ReplayRejected("non-demo source")
    return [
        f"Protocol: {initialized['protocolVersion']}",
        f"SYNTHETIC: {job['title']} ({job['id']})",
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario",
        choices=("unavailable", "synthetic", "non-demo-source", "fourth-tool", "empty"),
        default="synthetic",
    )
    args = parser.parse_args()
    try:
        lines = asyncio.run(replay(args.scenario))
    except ReplayRejected as error:
        print(f"STOP: {error}")
        return 2
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
