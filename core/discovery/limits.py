"""Limit enforcement and cooperative cancellation for discovery attempts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import time

from core.discovery.models import LimitKind


@dataclass(frozen=True, slots=True)
class AttemptLimits:
    """User-configured bounds for a single discovery attempt."""

    max_duration_seconds: int = 300
    max_network_requests: int = 100
    max_model_tokens: int = 50_000


class AttemptLimitExceededError(Exception):
    """Raised when an attempt reaches one of its configured limits."""

    def __init__(self, kind: LimitKind, limit_value: int, used_value: float) -> None:
        self.kind = kind
        self.limit_value = limit_value
        self.used_value = used_value
        super().__init__(self.human_reason)

    @property
    def human_reason(self) -> str:
        """Plain-language summary naming the exact limit that stopped the run."""
        if self.kind is LimitKind.TIME:
            return f"Reached time limit ({self.limit_value} s)."
        if self.kind is LimitKind.NETWORK:
            return f"Reached network request limit ({self.limit_value} requests)."
        return f"Reached model token limit ({self.limit_value} tokens)."


class StopRequestedError(Exception):
    """Raised when a user or administrator requests an active attempt to stop."""

    def __init__(self, actor_role: str = "user") -> None:
        self.actor_role = actor_role
        label = "administrator" if actor_role == "admin" else "user"
        super().__init__(f"Stopped by {label}.")


class LimitTracker:
    """Tracks resource usage against :class:`AttemptLimits` during execution."""

    def __init__(
        self,
        limits: AttemptLimits,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.limits = limits
        self._clock = clock or time.monotonic
        self._started_mono = self._clock()
        self.network_requests_used: int = 0
        self.model_tokens_used: int = 0

    @property
    def elapsed_seconds(self) -> float:
        """Wall-clock seconds elapsed since the tracker started."""
        return max(0.0, round(self._clock() - self._started_mono, 3))

    def check_time(self) -> None:
        """Raise :class:`AttemptLimitExceededError` if the time bound is reached."""
        elapsed = self.elapsed_seconds
        if elapsed >= self.limits.max_duration_seconds:
            raise AttemptLimitExceededError(
                LimitKind.TIME,
                self.limits.max_duration_seconds,
                elapsed,
            )

    def record_network_request(self, count: int = 1) -> None:
        """Consume network requests, raising if the budget would be exceeded."""
        self.check_time()
        if count < 0:
            raise ValueError("count must be non-negative")
        if self.network_requests_used + count > self.limits.max_network_requests:
            raise AttemptLimitExceededError(
                LimitKind.NETWORK,
                self.limits.max_network_requests,
                self.network_requests_used,
            )
        self.network_requests_used += count

    def can_spend_model_tokens(self, tokens: int) -> bool:
        """Return whether ``tokens`` fit within the remaining token budget."""
        if tokens < 0:
            return False
        if self.limits.max_model_tokens <= 0:
            return tokens == 0
        return (self.model_tokens_used + tokens) <= self.limits.max_model_tokens

    def record_model_tokens(self, tokens: int) -> None:
        """Record model token consumption; raise if the bound is reached/exceeded."""
        self.check_time()
        if tokens < 0:
            raise ValueError("tokens must be non-negative")
        if tokens == 0:
            return
        if self.model_tokens_used + tokens > self.limits.max_model_tokens:
            self.model_tokens_used = min(
                self.limits.max_model_tokens,
                self.model_tokens_used + tokens,
            )
            raise AttemptLimitExceededError(
                LimitKind.TOKENS,
                self.limits.max_model_tokens,
                self.model_tokens_used,
            )
        self.model_tokens_used += tokens
        if self.model_tokens_used >= self.limits.max_model_tokens:
            raise AttemptLimitExceededError(
                LimitKind.TOKENS,
                self.limits.max_model_tokens,
                self.model_tokens_used,
            )

    def check_all(self) -> None:
        """Verify all three bounds (time, network, tokens)."""
        self.check_time()
        if self.network_requests_used >= self.limits.max_network_requests:
            raise AttemptLimitExceededError(
                LimitKind.NETWORK,
                self.limits.max_network_requests,
                self.network_requests_used,
            )
        if (
            self.limits.max_model_tokens > 0
            and self.model_tokens_used >= self.limits.max_model_tokens
        ):
            raise AttemptLimitExceededError(
                LimitKind.TOKENS,
                self.limits.max_model_tokens,
                self.model_tokens_used,
            )


AttemptLimitExceeded = AttemptLimitExceededError
