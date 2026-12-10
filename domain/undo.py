"""Self-contained, HMAC-signed selection and undo tokens.

These tokens are stateless: the server signs a bounded payload with the existing
application JWT secret and verifies it on the next request, so no new table or
migration is needed. A selection token binds the normalized job filter to one
user and an explicit expiry. An undo token additionally binds the action and
both the prior and the resulting full per-user states, which lets a restarted
process still restore the truth PostgreSQL recorded.

Every decode path verifies the signature with a constant-time comparison before
it trusts any field, rejects a token kind used on the wrong endpoint, and
reports expiry or a different user explicitly. Tokens are deliberately opaque to
clients; the secret is never embedded in a token or an error message.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from domain.jobs import JobAction

TOKEN_VERSION = 1
SELECTION_KIND: Literal["selection"] = "selection"
UNDO_KIND: Literal["undo"] = "undo"
MAX_TOKEN_LENGTH = 4 * 1024 * 1024
MAX_STATES = 500
MAX_FILTER_BYTES = 8 * 1024
MAX_FILTER_KEYS = 24


class TokenError(ValueError):
    """A token is malformed, tampered with, or otherwise unusable."""


class TokenExpired(TokenError):
    """The signed expiry is at or before the verification moment."""


class TokenKindMismatch(TokenError):
    """A selection token was presented where an undo token was required."""


class TokenUserMismatch(TokenError):
    """A validly signed token belongs to a different user."""


class UndoConflict(RuntimeError):
    """An intervening change means the undo token no longer describes reality."""

    def __init__(self, posting_id: UUID | None = None) -> None:
        super().__init__("job state changed after the action; undo was not applied")
        self.posting_id = posting_id


class UndoState(BaseModel):
    """One complete per-user state captured by an undo token."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    posting_id: UUID
    action: JobAction
    archived: bool
    note: str | None = None
    reason: str | None = None
    updated_at: datetime | None = None


class SelectionToken(BaseModel):
    """A normalized filter bound to one user and an explicit expiry."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    filters: dict[str, Any]
    expires_at: datetime
    user_id: UUID

    @field_validator("filters")
    @classmethod
    def _bounded_filters(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > MAX_FILTER_KEYS:
            raise ValueError("selection filter is too large")
        try:
            encoded = json.dumps(
                value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        except (TypeError, ValueError):
            raise ValueError("selection filter must be JSON serializable") from None
        if len(encoded) > MAX_FILTER_BYTES:
            raise ValueError("selection filter is too large")
        return value

    @field_validator("expires_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("expires_at must be timezone-aware")
        return value


class UndoToken(BaseModel):
    """The action plus the full states before and after it, bound to one user."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    previous_states: list[UndoState] = Field(min_length=1, max_length=MAX_STATES)
    resulting_states: list[UndoState] = Field(min_length=1, max_length=MAX_STATES)
    expires_at: datetime
    user_id: UUID
    action: JobAction

    @field_validator("expires_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("expires_at must be timezone-aware")
        return value

    @model_validator(mode="after")
    def _matching_ids(self) -> UndoToken:
        previous = [state.posting_id for state in self.previous_states]
        resulting = [state.posting_id for state in self.resulting_states]
        if len(previous) != len(set(previous)):
            raise ValueError("previous states must not repeat a posting")
        if set(previous) != set(resulting):
            raise ValueError("previous and resulting states must describe the same postings")
        return self


def _b64encode(payload: bytes) -> str:
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise TokenError("token is malformed")
    padding = "=" * (-len(value) % 4)
    try:
        decoded = base64.b64decode(value + padding, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise TokenError("token is malformed") from None
    # Python's decoder ignores trailing padding bits, so several spellings can
    # decode to the same bytes. Accept only the one canonical URL-safe no-padding
    # spelling; this rejects non-zero padding bits and padded or non-canonical
    # forms that would otherwise authenticate as the same signature.
    if _b64encode(decoded) != value:
        raise TokenError("token is malformed")
    return decoded


def _signature(secret: str, payload: bytes) -> bytes:
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _encode(secret: str, kind: str, body: dict[str, Any]) -> str:
    if not isinstance(secret, str) or not secret:
        raise TokenError("token signing is not configured")
    payload = _canonical({"v": TOKEN_VERSION, "kind": kind, **body})
    token = f"{_b64encode(payload)}.{_b64encode(_signature(secret, payload))}"
    if len(token) > MAX_TOKEN_LENGTH:
        raise TokenError("token is too large")
    return token


def _unverified(secret: str, token: object) -> dict[str, Any]:
    if not isinstance(secret, str) or not secret:
        raise TokenError("token signing is not configured")
    if not isinstance(token, str) or not token:
        raise TokenError("token is malformed")
    if len(token) > MAX_TOKEN_LENGTH:
        raise TokenError("token is too large")
    parts = token.split(".")
    if len(parts) != 2:
        raise TokenError("token is malformed")
    payload = _b64decode(parts[0])
    supplied = _b64decode(parts[1])
    expected = _signature(secret, payload)
    if not hmac.compare_digest(supplied, expected):
        raise TokenError("token signature is invalid")
    try:
        document = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise TokenError("token is malformed") from None
    if not isinstance(document, dict) or document.get("v") != TOKEN_VERSION:
        raise TokenError("token version is unsupported")
    return document


def _expired(expires_at: datetime, now: datetime) -> bool:
    if expires_at.utcoffset() is None:
        return True
    if now.utcoffset() is None:
        raise TokenError("verification time must be timezone-aware")
    return expires_at <= now


def encode_selection_token(secret: str, token: SelectionToken) -> str:
    return _encode(secret, SELECTION_KIND, token.model_dump(mode="json"))


def decode_selection_token(
    secret: str,
    token: str,
    *,
    user_id: UUID,
    now: datetime | None = None,
) -> SelectionToken:
    document = _unverified(secret, token)
    if document.get("kind") != SELECTION_KIND:
        raise TokenKindMismatch("token is not a selection token")
    body = {key: value for key, value in document.items() if key not in {"v", "kind"}}
    try:
        parsed = SelectionToken.model_validate(body)
    except ValidationError:
        raise TokenError("token is malformed") from None
    if parsed.user_id != user_id:
        raise TokenUserMismatch("token belongs to a different user")
    if _expired(parsed.expires_at, now or datetime.now(UTC)):
        raise TokenExpired("token has expired")
    return parsed


def encode_undo_token(secret: str, token: UndoToken) -> str:
    return _encode(secret, UNDO_KIND, token.model_dump(mode="json"))


def decode_undo_token(
    secret: str,
    token: str,
    *,
    user_id: UUID,
    now: datetime | None = None,
) -> UndoToken:
    document = _unverified(secret, token)
    if document.get("kind") != UNDO_KIND:
        raise TokenKindMismatch("token is not an undo token")
    body = {key: value for key, value in document.items() if key not in {"v", "kind"}}
    try:
        parsed = UndoToken.model_validate(body)
    except ValidationError:
        raise TokenError("token is malformed") from None
    if parsed.user_id != user_id:
        raise TokenUserMismatch("token belongs to a different user")
    if _expired(parsed.expires_at, now or datetime.now(UTC)):
        raise TokenExpired("token has expired")
    return parsed


__all__ = [
    "MAX_FILTER_BYTES",
    "MAX_FILTER_KEYS",
    "MAX_STATES",
    "MAX_TOKEN_LENGTH",
    "SELECTION_KIND",
    "TOKEN_VERSION",
    "UNDO_KIND",
    "SelectionToken",
    "TokenError",
    "TokenExpired",
    "TokenKindMismatch",
    "TokenUserMismatch",
    "UndoConflict",
    "UndoState",
    "UndoToken",
    "decode_selection_token",
    "decode_undo_token",
    "encode_selection_token",
    "encode_undo_token",
]
