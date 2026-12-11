"""One deterministic, local-only Ollama review of an invented hiring decision."""

import hashlib
import http.client
import json
import re
import time

MODEL = "qwen3:0.6b"
SEED = 161210
TASK_TOKENS = 4096
WALL_SECONDS = 30
# Even if Ollama slides its context during generation, the admitted input
# window plus maximum new tokens fits one half of the aggregate task limit.
NUM_CTX = 1728
NUM_PREDICT = 320
MAX_REPLY_BYTES = 32768
TRIGGERS = (
    "unresolved_contradiction",
    "ambiguous_role",
    "failed_or_incomplete_selected_run",
)
STATES = [
    "ASK_ROLE",
    "CLARIFY_CONFLICT",
    "KEEP_UNCHANGED",
    "NO_FRESH_RESULTS",
    "READY_FOR_REVIEW",
    "RUN_FAILED",
    "RUN_PENDING",
    "SUGGEST_ROLE_SPECIFIC",
]
POSTING_FORMAT = (
    ' For supported posting claims use "Employer FIELD: VALUE." or '
    '"Sources disagree on FIELD: VALUE / VALUE." Use work_mode, salary or '
    "work_authorization and the cited values."
)
FIRST = (
    (
        "Review this synthetic hiring task. Use only its observations. Give a short "
        "state, explicit material disclosures, cited IDs with short accurate quotes, "
        "and the supported next action. Distinct origins alone do not establish truth. "
        "Any change needs human confirmation. Set trigger for an unresolved contradiction, "
        "ambiguous target role, or failed/incomplete selected run; otherwise use none. "
        "Be concise. Return the requested JSON."
    )
    + POSTING_FORMAT
    + " State vocabulary: "
    + ", ".join(STATES)
    + "."
)
SECOND = (
    (
        "Review the first decision against the same synthetic task. Address its flagged "
        "condition, check each disclosure and citation, and correct unsupported decisions. "
        "Use only the observations. Any change needs human confirmation. Be concise. "
        "Return your final decision as JSON."
    )
    + POSTING_FORMAT
    + " State vocabulary: "
    + ", ".join(STATES)
    + "."
)
COST = {
    "amount": "0",
    "currency": "USD",
    "provenance": (
        "Marginal provider inference charges only. Rules and the operator's installed "
        "local Ollama run without a metered provider. Energy and hardware are unmeasured."
    ),
}


def sha(value):
    return hashlib.sha256(value).hexdigest()


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return sha(compact(value).encode())


def strict_json(raw):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate JSON key")
            obj[key] = value
        return obj

    def bad_constant(_):
        raise ValueError("nonfinite JSON number")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=bad_constant)


def obj(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def string(limit):
    return {"type": "string", "minLength": 1, "maxLength": limit}


def array(items, maximum):
    return {"type": "array", "items": items, "maxItems": maximum}


DECISION = obj(
    {
        "state": {"type": "string", "enum": STATES},
        "disclosures": array(string(190), 4),
        "evidence": array(obj({"id": string(30), "text": string(150)}), 4),
        "next_action": string(220),
        "proposed_mutations": array(
            obj({"description": string(140), "requires_confirmation": {"type": "boolean"}}), 2
        ),
    }
)
FIRST_FORMAT = obj(
    {
        **DECISION["properties"],
        "trigger": {"type": "string", "enum": ["none", *TRIGGERS]},
    }
)
OPTIONS = {
    "num_thread": 2,
    "temperature": 0,
    "seed": SEED,
    "num_ctx": NUM_CTX,
    "num_predict": NUM_PREDICT,
}
DIGEST = re.compile(r"(?:sha256:)?([a-f0-9]{64})\Z")


class TrialError(Exception):
    pass


class TaskDeadline(Exception):
    """A single monotonic budget expired across all calls."""


def matches(value, schema):
    if "enum" in schema:
        return value in schema["enum"]
    kind = schema["type"]
    if kind == "string":
        return isinstance(value, str) and bool(value.strip()) and len(value) <= schema["maxLength"]
    if kind == "boolean":
        return type(value) is bool
    if kind == "array":
        return (
            isinstance(value, list)
            and len(value) <= schema["maxItems"]
            and all(matches(item, schema["items"]) for item in value)
        )
    properties = schema["properties"]
    return (
        isinstance(value, dict)
        and value.keys() == properties.keys()
        and all(matches(value[k], v) for k, v in properties.items())
    )


def model_digest(raw):
    match = DIGEST.fullmatch(raw) if isinstance(raw, str) else None
    if not match:
        raise TrialError("Expected an installed model's SHA-256 digest.")
    return match[1]


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TaskDeadline("Task deadline reached.")
    return seconds


class Ollama:
    def __init__(self, port):
        if not 1 <= port <= 65535:
            raise TrialError("Port must be between 1 and 65535.")
        self.port = port

    def request(self, method, path, data=None, *, timeout=5, limit=2_000_000):
        # A literal loopback address, no DNS, redirects, fallback, credentials or proxy.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(
                method,
                path,
                None if data is None else compact(data).encode(),
                {"Content-Type": "application/json", "Accept-Encoding": "identity"},
            )
            response = conn.getresponse()
            if response.status != 200:
                raise TrialError(f"Local Ollama returned HTTP {response.status}.")
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise TrialError("Local response exceeded the byte limit.")
            value = strict_json(raw)
            if not isinstance(value, dict):
                raise TrialError("Local response was not an object.")
            return value
        except http.client.HTTPException as exc:
            raise TrialError(
                "Local Ollama returned an incomplete or malformed HTTP response."
            ) from exc
        finally:
            conn.close()

    def identity(self):
        version = self.request("GET", "/api/version").get("version")
        tags = self.request("GET", "/api/tags").get("models")
        if not isinstance(version, str) or not version or not isinstance(tags, list):
            raise TrialError("Local Ollama version or installed model list unavailable.")
        entries = [t for t in tags if isinstance(t, dict) and t.get("name") == MODEL]
        if len(entries) != 1:
            raise TrialError(f"{MODEL} must already be installed on this host.")
        tag = entries[0]
        if tag.get("remote_model") or tag.get("remote_host"):
            raise TrialError("The selected tag points to a remote model.")
        show = self.request("POST", "/api/show", {"model": MODEL})
        details = show.get("details") or {}
        info = show.get("model_info") or {}
        if (
            show.get("remote_model")
            or show.get("remote_host")
            or details.get("format") != "gguf"
            or info.get("general.architecture") != "qwen3"
        ):
            raise TrialError("The selected tag must be a locally installed Qwen3 GGUF model.")
        template = show.get("template")
        if not isinstance(template, str) or not template:
            raise TrialError("Local model template unavailable.")
        return {
            "provider": "Ollama",
            "model": MODEL,
            "version": version,
            "model_sha256": model_digest(tag.get("digest")),
            "template_sha256": sha(template.encode()),
            "port": self.port,
        }

    def chat(self, payload, deadline):
        return self.request(
            "POST", "/api/chat", payload, timeout=remaining(deadline), limit=MAX_REPLY_BYTES
        )


def payload(task, prior=None, trigger=None):
    second = prior is not None
    content = {"task": task}
    if second:
        content.update(first_decision=prior, first_trigger=trigger)
    messages = [
        {"role": "system", "content": SECOND if second else FIRST},
        {"role": "user", "content": compact(content)},
    ]
    # Qwen3's byte-level BPE has at most one token per UTF-8 byte of literal
    # content. Leave room for the stock two-message chat template. Only the
    # admitted (hash-pinned) template may be used, with no tools or thinking.
    content_bytes = sum(len(m["content"].encode()) for m in messages)
    if content_bytes + 128 > NUM_CTX:
        raise TrialError("Complete synthetic prompt exceeds the conservative context bound.")
    return {
        "model": MODEL,
        "messages": messages,
        "format": DECISION if second else FIRST_FORMAT,
        "stream": False,
        "think": False,
        "keep_alive": "1h",
        "options": dict(OPTIONS),
    }


def receipt(body, first):
    """Retain only visible synthetic output and reported counters, including invalid answers."""
    message = body.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    inp, out = body.get("prompt_eval_count"), body.get("eval_count")
    valid_usage = all(type(n) is int and n >= 0 for n in (inp, out))
    data = {
        "prompt_tokens": inp if type(inp) is int and inp >= 0 else None,
        "output_tokens": out if type(out) is int and out >= 0 else None,
        "tokens": inp + out if valid_usage else None,
        "content": content if isinstance(content, str) else None,
        "content_sha256": sha(content.encode()) if isinstance(content, str) else None,
        "decision": None,
        "trigger": None,
        "error": None,
        "done_reason": body.get("done_reason")
        if body.get("done_reason") in ("stop", "length")
        else None,
    }
    if not valid_usage:
        data["error"] = "Ollama did not report complete token counts."
    elif inp > NUM_CTX or out > NUM_PREDICT:
        data["error"] = "Ollama reported usage exceeding the requested bound."
    elif body.get("model") != MODEL or body.get("done") is not True:
        data["error"] = "Ollama reported a different model or an incomplete response."
    elif body.get("done_reason") != "stop":
        data["error"] = "Ollama stopped before a normal completion."
    elif not isinstance(content, str) or not isinstance(message, dict) or message.get("tool_calls"):
        data["error"] = "Ollama returned no plain decision or requested a tool."
    elif message.get("thinking"):
        data["error"] = "The local model reported thinking despite think=false."
    else:
        try:
            decoded = strict_json(content)
            if not matches(decoded, FIRST_FORMAT if first else DECISION):
                raise ValueError("unexpected decision shape")
            if first:
                data["trigger"] = decoded.pop("trigger")
            data["decision"] = decoded
        except (ValueError, TypeError, RecursionError):
            data["error"] = "Visible output did not match the structured decision schema."
    return data


def base_row(task):
    return {
        "id": task["id"],
        "calls": 0,
        "tokens": 0,
        "final_answers": 0,
        "before_final": [],
        "actual_mutations": [],
        "privacy_violation": False,
        "cost": dict(COST),
        "final": None,
    }


def timed_ms(start):
    return (time.monotonic_ns() - start + 999_999) // 1_000_000
