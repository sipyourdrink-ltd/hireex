"""Unmounted, read-only Streamable HTTP integration component.

No CLI, listener, account store, built-in credentials or token issuer. A host
must supply a trusted verifier and a user-scoped reader. Only synthetic
fixtures are wired in this repository. See docs/mcp-remote-review.md.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from mcp.review_protocol import _VERSION, MODERN_VERSION, handle_review_request, review_error
from mcp.tools import ToolError, _Review
from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, Router
from starlette.types import Receive, Scope, Send

from domain.job_query import JobFilter
from domain.search_brief import MAX_EXAMINED, build_search_brief

REVIEW_PATH = "/mcp/review"
METADATA_PATH = "/.well-known/oauth-protected-resource" + REVIEW_PATH
REVIEW_SCOPE = "jobs:review"
MAX_BODY_BYTES = 64 * 1024
_BEARER = re.compile(r"(?i:Bearer) +([A-Za-z0-9._~+/-]+=*)")
_NAME_KEYS = {"tools/call": "name", "prompts/get": "name", "resources/read": "uri"}


class VerifiedGrant(BaseModel):
    """Trusted verifier output only, never populated from request data here.

    Verify the token and client grant, active account, revocation and current
    job-sharing consent on every request. Consent must belong to this subject
    and grant. Return None when any required check cannot be performed.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    issuer: str
    audience: str
    expires_at: AwareDatetime
    revoked: bool
    scopes: frozenset[str]
    review_consent_for: UUID | None


@dataclass(frozen=True)
class ReviewPage:
    """The reader must enforce this owner in storage before querying or paging."""

    user_id: UUID
    page: Mapping[str, Any]


Verify = Callable[[str], Awaitable[VerifiedGrant | None]]
ReadPage = Callable[[UUID, JobFilter], Awaitable[ReviewPage]]


def _one(headers: Headers, key: str) -> str:
    values = headers.getlist(key)
    return values[0] if len(values) == 1 else ""


def _matches(headers: Headers, message: dict[str, Any]) -> bool:
    method = _one(headers, "mcp-method")
    version = _one(headers, "mcp-protocol-version")
    params = message["params"]
    if not re.fullmatch(r"[!-~]+", method) or method != message.get("method"):
        return False
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", version) or (
        version != params["_meta"].get(_VERSION)
    ):
        return False
    if method not in _NAME_KEYS:
        return "mcp-name" not in headers
    name = _one(headers, "mcp-name")
    if not name or not name.isascii() or not name.isprintable() or name != name.strip():
        return False
    if name.startswith("=?base64?") and name.endswith("?="):
        try:
            name = base64.b64decode(name[9:-2], validate=True).decode("utf-8")
        except ValueError:
            return False
    expected = params.get(_NAME_KEYS[method])
    return isinstance(expected, str) and name == expected


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


async def _review(user_id: UUID, arguments: dict[str, Any], read_page: ReadPage) -> dict[str, Any]:
    try:
        args = _Review.model_validate(arguments)
        query = JobFilter(
            q=args.q,
            company_exact=args.company,
            action="open",
            archived=False,
            closed=False,
            sort="adjusted",
            page=1,
            page_size=MAX_EXAMINED,
        )
    except ValidationError:
        raise ToolError("invalid_params", "arguments are invalid") from None
    try:
        results = await read_page(user_id, query)
        if results.user_id != user_id:
            raise ValueError
        for row in results.page["items"]:
            if "user_id" in row and str(row["user_id"]) != str(user_id):
                raise ValueError
            if query.q and not any(
                query.q.casefold() in row[key].casefold() for key in ("title", "company")
            ):
                raise ValueError
            if query.company_exact is not None and (
                " ".join(row["company"].split()).casefold() != query.company_exact.casefold()
            ):
                raise ValueError
        return build_search_brief(results.page, work_type=args.work_type)
    except Exception:
        # Reader errors (even ToolError) can contain private details.
        raise ToolError("results_unavailable", "Cannot verify collected jobs.") from None


@dataclass(frozen=True)
class _Endpoint:
    origin: str
    issuer: str
    verify: Verify
    read_page: ReadPage

    @property
    def resource(self) -> str:
        return self.origin + REVIEW_PATH

    def _challenge(self, status: int = 401, error: str | None = None) -> Response:
        challenge = (
            f'Bearer resource_metadata="{self.origin}{METADATA_PATH}", scope="{REVIEW_SCOPE}"'
        )
        if error:
            challenge += f', error="{error}"'
        return Response(status_code=status, headers={"WWW-Authenticate": challenge})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = await self.respond(Request(scope, receive))
        response.headers["Cache-Control"] = "no-store"
        await response(scope, receive, send)

    async def respond(self, request: Request) -> Response:
        headers = request.headers
        if (
            request.scope["scheme"] != "https"
            or _one(headers, "host") != urlsplit(self.origin).netloc
            or ("origin" in headers and _one(headers, "origin") != self.origin)
        ):
            return Response(status_code=403)
        if request.scope["query_string"]:
            return Response(status_code=400)
        if request.scope["path"] == METADATA_PATH:
            if request.method != "GET":
                return Response(status_code=405, headers={"Allow": "GET"})
            return JSONResponse(
                {
                    "resource": self.resource,
                    "authorization_servers": [self.issuer],
                    "scopes_supported": [REVIEW_SCOPE],
                    "bearer_methods_supported": ["header"],
                }
            )
        if request.scope["path"] != REVIEW_PATH:
            return Response(status_code=404)
        if request.method != "POST":
            return Response(status_code=405, headers={"Allow": "POST"})
        credentials = headers.getlist("authorization")
        if not credentials:
            return self._challenge()
        if len(credentials) != 1 or "," in credentials[0]:
            return self._challenge(400, "invalid_request")
        credential = credentials[0]
        match = _BEARER.fullmatch(credential) if len(credential) <= 8192 else None
        if not match:
            return self._challenge()
        if _one(headers, "content-type").partition(";")[0].strip().lower() != "application/json":
            return Response(status_code=415)
        accepted = {
            part.partition(";")[0].strip().lower()
            for field in headers.getlist("accept")
            for part in field.split(",")
            if not re.search(r";\s*q\s*=\s*0(?:\.0*)?\s*(?:;|$)", part, re.I)
        }
        if not {"application/json", "text/event-stream"} <= accepted:
            return Response(status_code=406)
        if "content-length" in headers:
            length = _one(headers, "content-length")
            if not re.fullmatch("[0-9]{1,20}", length):
                return Response(status_code=400)
            if int(length) > MAX_BODY_BYTES:
                return Response(status_code=413)
        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BODY_BYTES:
                    return Response(status_code=413)
                body.extend(chunk)
        except ClientDisconnect:
            return Response(status_code=400)
        # A slow upload must not extend expiry. No identity is cached across calls.
        try:
            grant = await self.verify(match[1])
        except Exception:
            return Response(status_code=503)
        if (
            not isinstance(grant, VerifiedGrant)
            or grant.issuer != self.issuer
            or grant.audience != self.resource
            or grant.revoked
            or grant.expires_at <= datetime.now(UTC)
        ):
            return self._challenge(error="invalid_token")
        if REVIEW_SCOPE not in grant.scopes:
            return self._challenge(403, "insufficient_scope")
        if grant.review_consent_for != grant.user_id:
            return Response(status_code=403)

        try:
            message = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
            # Reject non-finite numbers and unpaired surrogates before dispatch.
            json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (ValueError, RecursionError):
            return JSONResponse(review_error(None, -32700, "parse error"), status_code=400)
        identifier = message.get("id") if isinstance(message, dict) else None
        if isinstance(identifier, bool) or not isinstance(identifier, (int, str)):
            return JSONResponse(review_error(None, -32600, "invalid request"), status_code=400)
        params = message.get("params")
        meta = params.get("_meta") if isinstance(params, dict) else None
        if not isinstance(meta, dict) or not isinstance(meta.get(_VERSION), str):
            detail = f"missing request metadata, supported version {MODERN_VERSION}"
            return JSONResponse(review_error(identifier, -32602, detail), status_code=400)
        if not _matches(headers, message):
            return JSONResponse(
                review_error(identifier, -32020, "header mismatch"), status_code=400
            )

        async def review(arguments: dict[str, Any]) -> dict[str, Any]:
            return await _review(grant.user_id, arguments, self.read_page)

        reply = await handle_review_request(message, review=review)
        assert reply is not None  # Notifications are not accepted by this HTTP revision.
        code = reply.get("error", {}).get("code")
        status = {-32601: 404, -32603: 500}.get(code, 400) if code else 200
        return JSONResponse(reply, status_code=status)


def create_review_app(*, origin: str, issuer: str, verify: Verify, read_page: ReadPage) -> Router:
    """Build a separate ASGI component. Neither Hireex app entry point mounts it."""
    if not callable(verify) or not callable(read_page):
        raise TypeError("a grant verifier and a scoped reader are required")
    for value in (origin, issuer):
        url = urlsplit(value)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.port == 0
            or "?" in value
            or "#" in value
            or not value.isascii()
            or not value.isprintable()
            or '"' in value
            or " " in value
            or "\\" in value
        ):
            raise ValueError("expected an HTTPS origin and issuer")
    if urlsplit(origin).path:
        raise ValueError("the resource origin cannot include a path")
    endpoint = _Endpoint(origin, issuer, verify, read_page)
    return Router(
        routes=[Route(REVIEW_PATH, endpoint), Route(METADATA_PATH, endpoint)],
        redirect_slashes=False,
    )
