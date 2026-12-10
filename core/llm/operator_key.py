"""Operator environment keys are for CLI and evaluation commands only.

Every user-facing model call runs on the user's own key or local model.
Installation-wide keys from the environment (``OPENROUTER_API_KEY``,
``OPENAI_API_KEY`` / ``HIREEX_LLM__OPENAI_API_KEY`` and the like) are never
used for them. They may be used only by an operator's CLI or evaluation
command that opts in explicitly: ``HIREEX_ALLOW_OPERATOR_KEY_FOR_CLI=1`` (or
``--use-operator-key``) on the ``python __main__.py`` entry point, which
calls :func:`allow_for_cli`. The API never calls it, so the API process
never reads an operator key, whatever its environment holds.
"""

from __future__ import annotations

import os
from typing import Final

FLAG_ENV: Final = "HIREEX_ALLOW_OPERATOR_KEY_FOR_CLI"
_TRUTHY: Final = frozenset({"1", "true", "yes", "on"})

_allowed = False


class OperatorKeyNotAllowedError(RuntimeError):
    """An installation-wide key was needed outside an opted-in CLI command."""

    def __init__(self, what: str) -> None:
        super().__init__(
            f"{what} would use an installation-wide key. Those keys are used "
            f"only by CLI or evaluation commands run with {FLAG_ENV}=1 "
            "(or --use-operator-key); user-facing calls run on the user's "
            "own key or local model."
        )


def flag_set() -> bool:
    """Whether the CLI opt-in environment flag is set."""
    return os.environ.get(FLAG_ENV, "").strip().lower() in _TRUTHY


def allow_for_cli() -> None:
    """Allow operator keys in this process (CLI entry point only)."""
    global _allowed  # noqa: PLW0603 - one process-wide switch, set once by the CLI
    _allowed = True


def reset() -> None:
    """Withdraw the opt-in (tests)."""
    global _allowed  # noqa: PLW0603
    _allowed = False


def operator_key_allowed() -> bool:
    """Whether this process may use an installation-wide key."""
    return _allowed


__all__ = [
    "FLAG_ENV",
    "OperatorKeyNotAllowedError",
    "allow_for_cli",
    "flag_set",
    "operator_key_allowed",
    "reset",
]
