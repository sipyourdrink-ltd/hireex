"""Stable identity of a public source statement, independent of observation time."""

import json
from hashlib import sha256

CLAIM_PATTERN = r"^claim_[0-9a-f]{64}$"


def claim_fingerprint(
    job_id: str, field: str, source: str, kind: str, lineage: str | None, value: str, quote: str,
) -> str:
    identity = (job_id, field, source, kind, lineage or source, value, quote)
    encoded = json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()
    return "claim_" + sha256(encoded).hexdigest()
