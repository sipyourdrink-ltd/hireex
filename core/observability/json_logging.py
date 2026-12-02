"""JSON log formatter + single-init helper (MT-193).

Replaces the mixed printf / structlog setup with one structured pipeline.
Every log record is emitted as a single JSON line on stdout, with the
following minimum fields:

* ``timestamp`` — ISO-8601 UTC.
* ``level``     — log level name.
* ``name``      — logger name (module path).
* ``message``   — the formatted message.
* ``trace_id``  — the active trace id (MT-192) or ``null``.
* ``logger.extra`` — any extra fields the caller passed.

The CLI (``__main__.py``) and the api / worker entrypoints all call
:func:`configure_json_logging` once at startup. Calling it twice is a
no-op (the existing handlers are replaced atomically).
"""

from __future__ import annotations

import logging
import sys
from typing import Any

try:
    from pythonjsonlogger import json as _pjl  # python-json-logger >=3

    JsonFormatter = _pjl.JsonFormatter
except Exception:
    from pythonjsonlogger import jsonlogger  # type: ignore[no-redef]

    JsonFormatter = jsonlogger.JsonFormatter

from core.observability.tracing import get_trace_id


class _TraceIdJsonFormatter(JsonFormatter):  # type: ignore[misc]
    """JSON formatter that always injects ``trace_id``.

    ``python-json-logger`` exposes ``add_fields`` for hookable extras —
    we inject ``trace_id`` from the contextvar and rename the noisy
    legacy field names (``asctime``→``timestamp``, ``levelname``→``level``).
    """

    def add_fields(  # type: ignore[override]
        self,
        log_record: dict[str, Any],
        record: logging.LogRecord,
        message_dict: dict[str, Any],
    ) -> None:
        super().add_fields(log_record, record, message_dict)
        # Always present, ``None`` is acceptable JSON.
        log_record.setdefault("trace_id", get_trace_id())
        if "timestamp" not in log_record and "asctime" in log_record:
            log_record["timestamp"] = log_record.pop("asctime")
        if "level" not in log_record and "levelname" in log_record:
            log_record["level"] = log_record.pop("levelname")


def configure_json_logging(level: int = logging.INFO) -> None:
    """Install the JSON formatter on the root logger.

    Idempotent: every call replaces the root handlers, so a CLI tool that
    re-imports ``api.main`` does not double-log. Uvicorn's per-handler
    configuration is intentionally cleared so the api emits a single
    stream of records that the aggregator can parse without a
    multi-format dispatcher.

    Args:
        level: Root log level. Defaults to ``INFO``.
    """
    handler = logging.StreamHandler(sys.stdout)
    formatter = _TraceIdJsonFormatter(
        fmt="%(asctime)s %(name)s %(levelname)s %(message)s",
        rename_fields={"asctime": "timestamp", "levelname": "level"},
    )
    handler.setFormatter(formatter)

    root = logging.getLogger()
    # Replace, don't append — atomic swap keeps double-init from
    # tee-ing every record twice.
    root.handlers = [handler]
    root.setLevel(level)

    # Tame uvicorn / fastapi noise: route through the root pipeline so
    # the JSON contract is consistent. ``propagate=True`` is the default;
    # we only need to clear any handlers uvicorn installed first.
    for noisy in ("uvicorn", "uvicorn.access", "uvicorn.error", "fastapi"):
        lg = logging.getLogger(noisy)
        lg.handlers = []
        lg.propagate = True
        lg.setLevel(level)


__all__ = ("configure_json_logging",)
