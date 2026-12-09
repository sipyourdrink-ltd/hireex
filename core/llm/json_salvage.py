r"""Best-effort salvage layer for LLM JSON outputs (MT-940).

Free-tier OpenRouter models occasionally wrap a perfectly-shaped JSON
body in markdown fences, leak trailing commas, or surround the payload
with chat-style prose ("Sure, here's the JSON: ..."). The MT-939
fallback chain catches these by burning a 5-15 s OR round-trip on the
next tier — the wrapped body itself is 99 % valid JSON.

This module exposes :func:`salvage_json`, which tries cheap-to-expensive
strategies in order and returns ``None`` only when every strategy
fails. Callers use it as a soft pre-step before raising the
``ValueError`` that signals the fallback chain to advance.

Order:
    1. ``json.loads`` on the raw string.
    2. ``json.loads`` after stripping the largest ``\`\`\`...\`\`\``` fence.
    3. ``json_repair.loads`` on the raw string.
    4. ``json_repair.loads`` on the largest balanced ``{...}`` /
       ``[...]`` substring.

The function never raises — every failure becomes ``None`` so the
caller controls the fall-through vs. hard-error decision.
"""

from __future__ import annotations

import json
import re

# Non-greedy match against any opening fence (``\`\`\``` or
# ``\`\`\`json`` / ``\`\`\`JSON`` / ``\`\`\`javascript``) so the LARGEST
# balanced fence wins. ``re.DOTALL`` lets ``.`` cross newlines so a
# multi-line JSON body parses cleanly.
_FENCE_RE: re.Pattern[str] = re.compile(
    r"```(?:json|javascript|js)?\s*(.+?)\s*```",
    re.DOTALL | re.IGNORECASE,
)

# Top-level container openers we know how to balance.
_OPENERS: tuple[str, ...] = ("{", "[")
_CLOSERS: dict[str, str] = {"{": "}", "[": "]"}


def _strip_largest_fence(raw: str) -> str | None:
    r"""Return the text inside the LONGEST markdown fence, or ``None``.

    When several fences are present (rare, but free-tier models do it
    on the second turn of a multi-shot prompt) the longest body wins:
    it is overwhelmingly likely to be the JSON payload rather than a
    short prose snippet the model wrapped for emphasis.

    Args:
        raw: Raw text, possibly containing one or more
            ``\`\`\`...\`\`\``` blocks.

    Returns:
        The text inside the longest fence with surrounding whitespace
        stripped, or ``None`` if no fence is present.
    """
    matches = list(_FENCE_RE.finditer(raw))
    if not matches:
        return None
    longest = max(matches, key=lambda m: len(m.group(1)))
    return longest.group(1).strip()


def _largest_balanced_substring(raw: str) -> str | None:
    """Return the longest balanced ``{...}`` / ``[...]`` slice in ``raw``.

    Walks the string with a depth counter, skipping bytes inside string
    literals so a ``"}"`` inside a key/value does not close a brace.
    Tracks all balanced top-level closures and returns the widest one.

    Args:
        raw: Arbitrary text potentially containing a JSON-shaped block
            wrapped by prose.

    Returns:
        The largest balanced substring (inclusive of its outer
        delimiters), or ``None`` when no balanced container is found.
    """
    if not raw:
        return None
    best: tuple[int, int] | None = None  # (start, end_exclusive)
    stack: list[tuple[str, int]] = []  # [(closer_for_open, open_index), ...]
    in_string = False
    escape = False
    quote_char = ""
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote_char:
                in_string = False
            i += 1
            continue
        if ch in ('"', "'"):
            in_string = True
            quote_char = ch
            i += 1
            continue
        if ch in _OPENERS:
            stack.append((_CLOSERS[ch], i))
        elif stack and ch == stack[-1][0]:
            _, start = stack.pop()
            if not stack:
                end = i + 1
                length = end - start
                if best is None or length > (best[1] - best[0]):
                    best = (start, end)
        i += 1
    if best is None:
        return None
    return raw[best[0] : best[1]]


def _coerce_object(value: object) -> dict | list | None:
    """Return ``value`` only when it is a non-empty dict or list.

    ``json_repair.loads`` returns the empty string ``""`` for un-parseable
    input rather than raising — collapse that (and other non-container
    returns) to ``None`` so the caller's contract stays clean.
    """
    if isinstance(value, (dict, list)):
        return value
    return None


def salvage_json(raw: str | None) -> dict | list | None:  # noqa: PLR0912 — intentional 4-strategy ladder
    r"""Best-effort parse of LLM output into a Python object.

    Tries strategies in order, cheapest first:

    1. ``json.loads`` on the raw string.
    2. ``json.loads`` after stripping the largest ``\`\`\`...\`\`\``` fence.
    3. ``json_repair.loads`` on the raw string.
    4. ``json_repair.loads`` on the largest balanced ``{...}`` or
       ``[...]`` substring.

    Returns ``None`` when every strategy fails. Never raises — callers
    decide between fall-through (advance the model fallback chain) and
    a hard error.

    Args:
        raw: LLM-emitted text. ``None`` / empty / whitespace-only inputs
            short-circuit to ``None``.

    Returns:
        Parsed dict / list on success, ``None`` on every-strategy
        failure.
    """
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None

    # 1. Plain JSON. The 95 %+ happy path — the model honoured the
    # prompt contract verbatim.
    try:
        out = _coerce_object(json.loads(text))
        if out is not None:
            return out
    except (json.JSONDecodeError, ValueError):
        pass

    # 2. Strip a markdown fence (the canonical nvidia-nemotron miss).
    fenced = _strip_largest_fence(text)
    if fenced:
        try:
            out = _coerce_object(json.loads(fenced))
            if out is not None:
                return out
        except (json.JSONDecodeError, ValueError):
            pass

    # 3. ``json_repair`` on the raw body. Handles trailing commas,
    # unescaped quotes inside strings, truncated brace tails, and prose
    # surrounding the block. Import lazily so the LLM module's hot path
    # does not pay for a third-party import on cold boot.
    try:
        from json_repair import loads as _repair_loads
    except Exception:
        # No repair backend available — fall through with what we have.
        return None

    try:
        out = _coerce_object(_repair_loads(text))
        if out is not None:
            return out
    except Exception:  # noqa: S110 — best-effort salvage; fall through to step 4
        pass

    # 4. Largest balanced substring then ``json_repair``. Handles the
    # "{prose} {valid_json} {prose}" shape where the surrounding prose
    # confuses the repair backend's auto-anchoring heuristics.
    candidate = _largest_balanced_substring(text)
    if candidate:
        try:
            out = _coerce_object(_repair_loads(candidate))
            if out is not None:
                return out
        except Exception:  # noqa: S110 — best-effort salvage; final fallback
            pass
        try:
            out = _coerce_object(json.loads(candidate))
            if out is not None:
                return out
        except (json.JSONDecodeError, ValueError):
            pass

    return None


__all__ = ["salvage_json"]
