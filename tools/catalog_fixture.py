"""Serve the bundled fictional vacancy on loopback using the Python standard library."""

import argparse
import json
import re
import sys
from contextlib import suppress
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "examples"
OPERATIONS = {"/v1/check_job", "/v1/compare_public_claims", "/v1/job_changes", "/v1/check_claim"}
SCENARIOS = ("open", "closed", "expired", "withdrawn", "rate-limited", "unavailable")


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def fixture_server(port: int, scenario: str = "open") -> ThreadingHTTPServer:
    from domain.claim_identity import CLAIM_PATTERN, claim_fingerprint

    if scenario not in SCENARIOS:
        raise ValueError("unknown fixture scenario")
    card = json.loads((EXAMPLES / "catalog-check.json").read_text(encoding="utf-8"))
    observations = json.loads((EXAMPLES / "job-check.json").read_text(encoding="utf-8"))
    started = datetime.now(UTC).replace(microsecond=0)
    offset = started - datetime.fromisoformat(card["evaluated_at"])
    if scenario == "expired":
        offset -= timedelta(days=4)
    claims: dict[str, dict[str, str]] = {}
    public_claims: dict[str, dict[str, str]] = {}
    for item in observations["observations"]:
        claims.setdefault(item["source"], {})[item["field"]] = item["value"]
        closed = scenario == "closed" and item["field"] == "status"
        value = "closed" if closed else item["value"]
        key = claim_fingerprint(
            card["fingerprint"], item["field"], item["source"], item["kind"],
            item.get("lineage"), value, "closed" if closed else item["quote"],
        )
        checked = datetime.fromisoformat(item["observed_at"]) + offset
        public_claims[key] = {
            "field": item["field"], "value": value, "source": item["source"], "kind": item["kind"],
            "last_checked": stamp(checked),
            "expires_at": stamp(checked + timedelta(seconds=item["ttl_seconds"])),
        }
    claims[card["canonical_url"]]["title"] = card["fields"]["title"]
    for source in card["sources"]:
        for field in ("observed_at", "expires_at"):
            source[field] = stamp(datetime.fromisoformat(source[field]) + offset)
        if scenario == "closed":
            claims[source["url"]]["status"] = "closed"
    revision = {"closed": 1, "withdrawn": 3}.get(scenario, 2)

    def reply(path: str, key: str, since: int) -> dict:
        now = stamp(datetime.now(UTC))
        if path == "/v1/check_claim":
            fact = public_claims.get(key) if scenario != "withdrawn" else None
            result = {
                "synthetic": True, "recognized": fact is not None, "claim_fingerprint": key,
                "evaluated_at": now, "fingerprint": None, "last_checked": None,
            }
            if fact is not None:
                result.update(fact, fingerprint=card["fingerprint"],
                              fresh=fact["last_checked"] <= now < fact["expires_at"])
            return result
        result = deepcopy(card)
        known = key == card["fingerprint"]
        result.update(
            recognized=known,
            evaluated_at=now,
            catalog_revision=revision,
            job_revision=revision if known else None,
        )
        if not known:
            result.update(canonical_url=None, fingerprint=None)
        if not known or scenario == "withdrawn":
            result["sources"] = []
        for source in result["sources"]:
            source["fresh"] = source["observed_at"] <= now < source["expires_at"]
        fresh = {s["url"]: s for s in result["sources"] if s["fresh"]}
        result["next_expiry"] = min((s["expires_at"] for s in fresh.values()), default=None)
        result["conflicts"] = {}
        for field, refs in result["provenance"].items():
            result["provenance"][field] = [url for url in refs if url in fresh]
            values = sorted({claims[url][field] for url in fresh if field in claims[url]})
            if len(values) > 1:
                result["conflicts"][field] = values
            if field == "status":
                result[field] = claims[refs[0]][field] if result["provenance"][field] else "unknown"
            elif not result["provenance"][field]:
                result["fields"][field] = None
        if path == "/v1/compare_public_claims":
            for source in result["sources"]:
                source["claims"] = claims[source["url"]]
            result["fresh_lineages"] = sorted({s["lineage"] for s in fresh.values()})
        if path == "/v1/job_changes":
            statuses = (None, "closed", "open", "unknown")
            result = {
                field: result[field]
                for field in (
                    "recognized",
                    "synthetic",
                    "canonical_url",
                    "fingerprint",
                    "evaluated_at",
                    "catalog_revision",
                    "job_revision",
                )
            }
            result.update(since_revision=since, next_since_revision=revision, has_more=False)
            result["changes"] = [
                {
                    "revision": number,
                    "recorded_at": stamp(started - timedelta(hours=4 - number)),
                    "facts": {
                        "status": {"before": statuses[number - 1], "after": statuses[number]}
                    },
                    "source_changes": {},
                }
                for number in range(since + 1, revision + 1)
                if known
            ]
        return result

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def send_json(self, code: int, data: dict) -> None:
            encoded = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_POST(self) -> None:
            if self.path not in OPERATIONS:
                self.send_json(404, {})
                return
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Origin") or self.headers.get("Host") != host:
                self.send_json(403, {})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 512:
                    raise ValueError
                body = json.loads(self.rfile.read(length))
                expected = {"lookup"}
                if self.path == "/v1/job_changes":
                    expected.add("since_revision")
                if not isinstance(body, dict) or body.keys() != expected:
                    raise ValueError
                lookup, since = body["lookup"], body.get("since_revision", 0)
                pattern = CLAIM_PATTERN if self.path == "/v1/check_claim" else r"job_[0-9a-f]{64}"
                if not isinstance(lookup, str) or not re.fullmatch(pattern, lookup):
                    raise ValueError
                if type(since) is not int or not 0 <= since <= revision:
                    raise ValueError
            except ValueError:
                self.send_json(400, {})
                return
            code = {"rate-limited": 429, "unavailable": 503}.get(scenario, 200)
            self.send_json(code, reply(self.path, lookup, since) if code == 200 else {})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--scenario", choices=SCENARIOS, default="open")
    args = parser.parse_args()
    with fixture_server(args.port, args.scenario) as server:
        print(f"Synthetic catalog ({args.scenario}) on 127.0.0.1:{server.server_port}", flush=True)
        with suppress(KeyboardInterrupt):
            server.serve_forever()


if __name__ == "__main__":
    # Keep direct invocation from a source checkout independent of the working directory.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    main()
