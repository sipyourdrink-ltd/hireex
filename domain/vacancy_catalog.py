"""Optional read client for a reviewed vacancy catalog on the local machine.

Only a normalized vacancy fingerprint crosses the loopback boundary. A failure
never changes a saved vacancy, contact, decision or discovery result.
"""

from __future__ import annotations

import argparse
import json
import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, Literal

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from domain.job_card import public_link
from domain.public_job_check import PublicJob, validate_snapshot

Operation = Literal["check_job", "compare_public_claims", "job_changes"]


class Envelope(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    recognized: bool
    synthetic: bool
    canonical_url: str | None
    fingerprint: str | None
    catalog_revision: int = Field(ge=0)
    job_revision: int | None = Field(ge=0)
    evaluated_at: AwareDatetime
    next_expiry: AwareDatetime | None = None


def fingerprint(lookup: str) -> str:
    if re.fullmatch("job_[0-9a-f]{64}", lookup):
        return lookup
    return "job_" + sha256(public_link(lookup).encode()).hexdigest()


def _result(state: str) -> dict[str, Any]:
    return {"state": state, "status": "unknown", "recognized": False}


class VacancyCatalog:
    """An explicit local session with short caching and no implicit retries."""

    def __init__(self, port: int = 8765, *, transport: httpx.BaseTransport | None = None) -> None:
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid catalog port")
        self._client = httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            transport=transport,
            timeout=3,
            trust_env=False,
            follow_redirects=False,
        )
        self._cache: dict[str, tuple[datetime, datetime, dict[str, Any]]] = {}

    def close(self) -> None:
        self._client.close()
        self._cache.clear()

    def forget(self, lookup: str) -> None:
        self._cache.pop(fingerprint(lookup), None)

    def lookup(
        self,
        lookup: str,
        *,
        operation: Operation = "check_job",
        since_revision: int = 0,
        refresh: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        if operation not in ("check_job", "compare_public_claims", "job_changes"):
            raise ValueError("unknown catalog operation")
        if type(since_revision) is not int or not 0 <= since_revision < 2**53:
            raise ValueError("invalid revision")
        if operation != "job_changes" and since_revision:
            raise ValueError("use a revision only for job_changes")
        key = fingerprint(lookup)
        at = now or datetime.now(UTC)
        if at.tzinfo is None:
            raise ValueError("use a time with an offset")
        cached = self._cache.get(key)
        if not refresh and operation == "check_job" and cached and cached[0] <= at < cached[1]:
            return deepcopy(cached[2])
        self.forget(key)
        payload: dict[str, Any] = {"lookup": key}
        if operation == "job_changes":
            payload["since_revision"] = since_revision
        try:
            with self._client.stream("POST", "/v1/" + operation, json=payload) as response:
                if response.status_code == 429:
                    return _result("rate_limited")
                if response.status_code != 200:
                    return _result("unavailable")
                raw = bytearray()
                for chunk in response.iter_bytes(65536):
                    if len(raw) + len(chunk) > 1048576:
                        return _result("oversize")
                    raw.extend(chunk)
            meta = Envelope.model_validate_json(raw)
            if not meta.recognized:
                return _result("unknown")
            if (
                meta.fingerprint != key
                or not meta.canonical_url
                or fingerprint(meta.canonical_url) != key
            ):
                return _result("wrong_role")
            if meta.job_revision is None or meta.job_revision > meta.catalog_revision:
                return _result("invalid_response")
            doc: dict[str, Any] = json.loads(raw)
            if abs((at - meta.evaluated_at).total_seconds()) > 60:
                return _result("stale")
            if operation == "job_changes":
                cursor = doc.get("next_since_revision")
                if (
                    doc.get("since_revision") != since_revision
                    or type(cursor) is not int
                    or not since_revision <= cursor <= meta.catalog_revision
                    or not isinstance(doc.get("changes"), list)
                    or type(doc.get("has_more")) is not bool
                    or (doc.get("has_more") and cursor == since_revision)
                ):
                    return _result("invalid_response")
                return {"state": "changes", "result": doc}
            if (
                doc.get("status") not in ("open", "closed", "unknown")
                or not isinstance(doc.get("fields"), dict)
                or not isinstance(doc.get("sources"), list)
                or not isinstance(doc.get("conflicts"), dict)
            ):
                return _result("invalid_response")
            if meta.next_expiry is None or meta.next_expiry <= at:
                return _result("stale" if doc["sources"] else "withdrawn")
            if operation == "check_job":
                validate_snapshot(PublicJob.model_validate(doc), key, at)
            result = {"state": "current", "result": doc}
            if operation == "check_job":
                end = min(meta.next_expiry, at + timedelta(seconds=30))
                if len(self._cache) >= 128:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[key] = (at, end, deepcopy(result))
            return result
        except (ValidationError, ValueError, RecursionError, TypeError):
            return _result("invalid_response")
        except httpx.HTTPError:
            return _result("unavailable")

    def revisit(self, lookup: str, since_revision: int) -> dict[str, Any]:
        """A quiet feed can still have expired. Recheck the current facts separately."""
        history = self.lookup(lookup, operation="job_changes", since_revision=since_revision)
        current = self.lookup(lookup, refresh=True)
        return {"history": history, "current": current}


def main() -> int:
    parser = argparse.ArgumentParser(description="Read a reviewed job from an opt-in local catalog")
    parser.add_argument("fingerprint")
    parser.add_argument("--port", type=int, default=8765)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--compare", action="store_true")
    group.add_argument("--since", type=int)
    args = parser.parse_args()
    if not re.fullmatch("job_[0-9a-f]{64}", args.fingerprint):
        parser.error("pass a public job fingerprint")
    client = VacancyCatalog(port=args.port)
    try:
        if args.since is not None:
            answer = client.revisit(args.fingerprint, args.since)
        else:
            answer = client.lookup(
                args.fingerprint,
                operation="compare_public_claims" if args.compare else "check_job",
            )
        print(json.dumps(answer, sort_keys=True, ensure_ascii=False))
        return 0 if answer.get("current", answer)["state"] == "current" else 1
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
