"""Optional native Mac companion for Hireex running in Docker.

Run with ``uv run python -m app.apple_foundation_bridge``. The default listener
is loopback only. An explicit non-loopback listener requires a shared bearer
token; neither the token nor the prompt is logged. This service only invokes
the bundled native adapter and never sends data to a cloud provider.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import ipaddress
import os
from pathlib import Path
from typing import Annotated, Literal

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from domain.llm import (
    APPLE_LOCAL_TOKEN_ENV,
    APPLE_PROTOCOL_VERSION,
    DEFAULT_APPLE_LOCAL_MODEL,
    MAX_MESSAGES,
    MAX_OUTPUT_TOKENS,
    AppleLocalModelClient,
    ModelConfigurationError,
    ModelMessage,
    ModelRequest,
    ModelResponseError,
    ModelUnavailable,
)


class BridgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    messages: list[ModelMessage] = Field(min_length=1, max_length=MAX_MESSAGES)
    max_output_tokens: int = Field(default=1024, ge=1, le=MAX_OUTPUT_TOKENS)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0, allow_inf_nan=False)
    json_object_mode: bool = False


def create_bridge_app(*, binary: Path | None = None, token: str | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    generation_lock = asyncio.Lock()
    expected_token = token if token is not None else os.environ.get(APPLE_LOCAL_TOKEN_ENV)

    async def authorize(authorization: Annotated[str | None, Header()] = None) -> None:
        if expected_token is not None and not hmac.compare_digest(
            authorization or "", f"Bearer {expected_token}"
        ):
            raise HTTPException(status_code=401, detail="companion token required")

    @app.get("/health", dependencies=[Depends(authorize)])
    async def health() -> dict[str, object]:
        state = await AppleLocalModelClient.availability(binary=binary, native_only=True)
        return {"version": APPLE_PROTOCOL_VERSION, **state.model_dump()}

    @app.post("/complete", dependencies=[Depends(authorize)])
    async def complete(body: BridgeRequest) -> dict[str, object]:
        # The system model has bounded capacity. Refuse excess work instead of
        # creating an unbounded queue of native processes.
        try:
            await asyncio.wait_for(generation_lock.acquire(), timeout=1.0)
        except TimeoutError:
            raise HTTPException(status_code=503, detail="companion is busy") from None
        try:
            client = AppleLocalModelClient(binary, native_only=True)
            result = await client.complete(
                ModelRequest(
                    messages=body.messages,
                    model=DEFAULT_APPLE_LOCAL_MODEL,
                    max_output_tokens=body.max_output_tokens,
                    temperature=body.temperature,
                    json_object_mode=body.json_object_mode,
                )
            )
            return {
                "version": APPLE_PROTOCOL_VERSION,
                "content": result.content,
                "finish_reason": result.finish_reason,
            }
        except (ModelConfigurationError, ModelUnavailable):
            return {"version": APPLE_PROTOCOL_VERSION, "error": "model_unavailable"}
        except ModelResponseError as exc:
            # Reflect only the native adapter's fixed diagnostic codes, never
            # arbitrary provider output or request data.
            codes = {
                "Apple local model context is too small for this input": "context_size_exceeded",
                "Apple local model returned an invalid JSON object": "invalid_json",
                "Apple local model declined the request": "refusal",
            }
            return {
                "version": APPLE_PROTOCOL_VERSION,
                "error": codes.get(str(exc), "generation_failed"),
            }
        finally:
            generation_lock.release()

    return app


def validate_listener(host: str, token: str | None) -> None:
    """Wildcard/LAN listeners require an explicit secret shared with Hireex."""

    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if not loopback and (not token or len(token) < 32):
        raise ValueError(
            "a non-loopback listener requires HIREEX_APPLE_LOCAL_TOKEN (32+ characters)"
        )
    if token is not None and (not token.strip() or any(ord(char) < 33 for char in token)):
        raise ValueError(
            "HIREEX_APPLE_LOCAL_TOKEN must not contain whitespace or control characters"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=11435)
    args = parser.parse_args()
    token = os.environ.get(APPLE_LOCAL_TOKEN_ENV)
    try:
        validate_listener(args.host, token)
    except ValueError as exc:
        parser.error(str(exc))
    uvicorn.run(create_bridge_app(token=token), host=args.host, port=args.port, access_log=False)


if __name__ == "__main__":
    main()
