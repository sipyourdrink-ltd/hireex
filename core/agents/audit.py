"""HMAC audit-chain helpers for ``agent_audit_entries`` (blueprint §11).

Pure functions only: no DB I/O, no side effects apart from the optional
``logging.warning`` emitted by :func:`hmac_secret_from_env` when
``AGENT_AUDIT_HMAC_SECRET`` is unset. The chain helpers are called by
A-18 (audit emission) and by the unit tests that ship with this ticket.
"""

from __future__ import annotations

from collections.abc import Iterable
import hashlib
import hmac
import json
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

# Dev-default secret. Local-only tool, single user — see Notes §N2 of the
# A-01 ticket. Production must set ``AGENT_AUDIT_HMAC_SECRET`` in env.
_DEV_DEFAULT_SECRET = b"hireex-agent-audit-dev-default-v1"
_ENV_VAR = "AGENT_AUDIT_HMAC_SECRET"


def canonical_form(payload: dict[str, Any]) -> bytes:
    """Return a deterministic UTF-8 byte string for ``payload``.

    Uses ``sort_keys=True`` and compact ``separators=(",", ":")`` so the
    output is byte-identical across Python versions, dict orderings, and
    platforms. Intended to be the input to an HMAC over an audit entry.

    Args:
        payload: JSON-serializable mapping (dicts, lists, scalars).

    Returns:
        UTF-8 bytes of the canonicalized JSON form.
    """
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def compute_entry_hash(
    prev_hash: str | None,
    event: str,
    inputs_hash: str,
    outputs_hash: str | None,
    canonical_inputs: dict[str, Any],
    secret: bytes,
) -> str:
    """Return the HMAC-SHA256 hex digest for one audit entry.

    The hashed payload binds every chain-relevant field together. Missing
    values serialize as JSON ``null`` so empty strings and absent fields
    never collide.

    Args:
        prev_hash: Entry-hash of the previous chain row, or ``None`` on
            the genesis entry.
        event: Short event label (e.g. ``"signal.ingest"``).
        inputs_hash: SHA-256 hex of the call inputs (caller-computed).
        outputs_hash: SHA-256 hex of the call outputs, or ``None``.
        canonical_inputs: Mapping that will be canonicalized into the
            HMAC (e.g. ``ref_ids``). Sorted deterministically.
        secret: HMAC key bytes.

    Returns:
        Hex digest string (64 chars, lowercase).
    """
    payload = {
        "prev_hash": prev_hash,
        "event": event,
        "inputs_hash": inputs_hash,
        "outputs_hash": outputs_hash,
        "canonical_inputs": canonical_inputs,
    }
    return hmac.new(secret, canonical_form(payload), hashlib.sha256).hexdigest()


def verify_chain_entries(
    entries: Iterable[dict[str, Any]],
    secret: bytes,
) -> tuple[bool, int | None]:
    """Walk ``entries`` in order and verify HMAC + prev-hash linkage.

    Each entry must be a mapping with the keys ``prev_hash``, ``event``,
    ``inputs_hash``, ``outputs_hash``, ``entry_hash`` and ``ref_ids``.
    The first entry must have ``prev_hash is None``; every other entry's
    ``prev_hash`` must equal the preceding entry's ``entry_hash``.

    Args:
        entries: Ordered iterable of audit-entry dicts.
        secret: HMAC key bytes (same one used to produce ``entry_hash``).

    Returns:
        ``(True, None)`` if the chain validates end-to-end. Otherwise
        ``(False, index)`` where ``index`` is the 0-based position of the
        first offending entry. An empty iterable is treated as valid.
    """
    prev_hash: str | None = None
    for idx, entry in enumerate(entries):
        expected_prev = None if idx == 0 else prev_hash
        if entry.get("prev_hash") != expected_prev:
            return False, idx
        recomputed = compute_entry_hash(
            prev_hash=entry.get("prev_hash"),
            event=entry["event"],
            inputs_hash=entry["inputs_hash"],
            outputs_hash=entry.get("outputs_hash"),
            canonical_inputs=entry.get("ref_ids", {}),
            secret=secret,
        )
        if not hmac.compare_digest(recomputed, entry["entry_hash"]):
            return False, idx
        prev_hash = entry["entry_hash"]
    return True, None


def hmac_secret_from_env() -> bytes:
    """Return the HMAC secret from env, falling back to the dev default.

    Reads ``AGENT_AUDIT_HMAC_SECRET``. Emits a single ``warning`` via
    stdlib ``logging`` when the variable is unset so dev boots stay loud
    about the insecure default. Returns UTF-8 encoded bytes.

    Returns:
        Bytes suitable for use as an HMAC key.
    """
    raw = os.environ.get(_ENV_VAR)
    if not raw:
        logger.warning(
            "%s not set; using dev-default HMAC secret. Set this in prod.",
            _ENV_VAR,
        )
        return _DEV_DEFAULT_SECRET
    return raw.encode("utf-8")
