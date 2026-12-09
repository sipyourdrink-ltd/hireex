"""
Metrics and monitoring for JSON extraction strategies.
"""

from collections import Counter
from dataclasses import dataclass, field
import logging
from threading import Lock
import time
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class ExtractionMetrics:
    """Metrics for JSON extraction performance."""

    total_attempts: int = 0
    successful_extractions: int = 0
    failed_extractions: int = 0
    strategy_usage: Counter = field(default_factory=Counter)
    average_processing_time: float = 0.0
    total_processing_time: float = 0.0
    error_types: Counter = field(default_factory=Counter)

    def success_rate(self) -> float:
        """Calculate success rate percentage."""
        if self.total_attempts == 0:
            return 0.0
        return (self.successful_extractions / self.total_attempts) * 100

    def most_used_strategy(self) -> str | None:
        """Get the most frequently used strategy."""
        if not self.strategy_usage:
            return None
        return self.strategy_usage.most_common(1)[0][0]

    def update_processing_time(self, duration: float) -> None:
        """Update processing time metrics."""
        self.total_processing_time += duration
        if self.total_attempts > 0:
            self.average_processing_time = (
                self.total_processing_time / self.total_attempts
            )


class JsonExtractionMonitor:
    """Monitor and track JSON extraction performance."""

    def __init__(self) -> None:
        self._metrics = ExtractionMetrics()
        self._lock = Lock()
        self._recent_failures = []  # Store recent failures for analysis
        self._max_recent_failures = 100

    def record_attempt(
        self,
        success: bool,
        strategy: str | None = None,
        duration: float = 0.0,
        error: str | None = None,
    ) -> None:
        """Record an extraction attempt."""
        with self._lock:
            self._metrics.total_attempts += 1
            self._metrics.update_processing_time(duration)

            if success:
                self._metrics.successful_extractions += 1
                if strategy:
                    self._metrics.strategy_usage[strategy] += 1
            else:
                self._metrics.failed_extractions += 1
                if error:
                    self._metrics.error_types[error] += 1
                    # Store recent failure for analysis
                    self._recent_failures.append(
                        {
                            "timestamp": time.time(),
                            "error": error,
                            "strategy_attempted": strategy,
                        }
                    )
                    # Keep only recent failures
                    if len(self._recent_failures) > self._max_recent_failures:
                        self._recent_failures.pop(0)

    def get_metrics(self) -> dict[str, Any]:
        """Get current metrics."""
        with self._lock:
            return {
                "total_attempts": self._metrics.total_attempts,
                "successful_extractions": self._metrics.successful_extractions,
                "failed_extractions": self._metrics.failed_extractions,
                "success_rate": round(self._metrics.success_rate(), 2),
                "average_processing_time_ms": round(
                    self._metrics.average_processing_time * 1000, 2
                ),
                "strategy_usage": dict(self._metrics.strategy_usage),
                "most_used_strategy": self._metrics.most_used_strategy(),
                "error_types": dict(self._metrics.error_types),
                "recent_failure_count": len(self._recent_failures),
            }

    def get_recent_failures(self, limit: int = 10) -> list:
        """Get recent failures for debugging."""
        with self._lock:
            return self._recent_failures[-limit:] if self._recent_failures else []

    def reset_metrics(self) -> None:
        """Reset all metrics."""
        with self._lock:
            self._metrics = ExtractionMetrics()
            self._recent_failures.clear()

    def log_summary(self) -> None:
        """Log a summary of current metrics."""
        metrics = self.get_metrics()
        logger.info(
            f"JSON Extraction Summary: "
            f"{metrics['successful_extractions']}/{metrics['total_attempts']} successful "
            f"({metrics['success_rate']}%), "
            f"avg time: {metrics['average_processing_time_ms']}ms, "
            f"top strategy: {metrics['most_used_strategy']}",
        )

        if metrics["strategy_usage"]:
            logger.info(f"Strategy usage: {metrics['strategy_usage']}")

        if metrics["error_types"]:
            logger.warning(f"Error types: {metrics['error_types']}")


# Global monitor instance
_global_monitor = JsonExtractionMonitor()


def get_monitor() -> JsonExtractionMonitor:
    """Get the global extraction monitor."""
    return _global_monitor


def record_extraction_attempt(
    success: bool,
    strategy: str | None = None,
    duration: float = 0.0,
    error: str | None = None,
) -> None:
    """Convenience function to record an extraction attempt."""
    _global_monitor.record_attempt(success, strategy, duration, error)


def get_extraction_metrics() -> dict[str, Any]:
    """Convenience function to get current metrics."""
    return _global_monitor.get_metrics()


def log_extraction_summary() -> None:
    """Convenience function to log metrics summary."""
    _global_monitor.log_summary()
