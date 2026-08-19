"""Low-cardinality metrics, correlation IDs, and redacted structured logs."""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,100}$")
_SENSITIVE_KEY_RE = re.compile(r"(?:password|passwd|secret|token|authorization|cookie|set-cookie|api[_-]?key|ciphertext)", re.IGNORECASE)
_SENSITIVE_VALUE_RE = re.compile(r"(?i)(bearer\s+[^\s,;]+|(?:password|passwd|secret|token|api[_-]?key)\s*[=:]\s*[^\s,;]+)")

_request_context: ContextVar[dict[str, str] | None] = ContextVar("testops_request_context", default=None)

# This is deliberately a named registry: tests and reloads can create another
# registry without mutating the process-global default registry.
REGISTRY = CollectorRegistry(auto_describe=True)

API_REQUESTS = Counter("testops_api_requests_total", "API requests", ["method", "route", "status"], registry=REGISTRY)
API_DURATION = Histogram("testops_api_request_duration_seconds", "API request duration", ["method", "route"], registry=REGISTRY)
RUNS = Counter("testops_runs_total", "Terminal test runs", ["status", "source"], registry=REGISTRY)
RUN_DURATION = Histogram("testops_run_duration_seconds", "Test run duration", ["status"], registry=REGISTRY)
PLAN_RUNS = Counter("testops_plan_runs_total", "Terminal plan runs", ["status", "source"], registry=REGISTRY)
QUEUE_DEPTH = Gauge("testops_queue_depth", "Celery queue depth", ["queue"], registry=REGISTRY)
WORKERS = Gauge("testops_workers", "Workers by health status", ["status"], registry=REGISTRY)
STALE_RECOVERIES = Counter("testops_stale_recoveries_total", "Recovered stale execution records", ["kind", "result"], registry=REGISTRY)
EXECUTION_ERRORS = Counter("testops_execution_errors_total", "Execution errors", ["error_code"], registry=REGISTRY)
ARTIFACT_OPERATIONS = Counter("testops_artifact_operations_total", "Artifact operations", ["operation", "result"], registry=REGISTRY)
SECRET_ERRORS = Counter("testops_secret_configuration_errors_total", "Secret configuration errors", ["error_code"], registry=REGISTRY)
AUTH_REQUESTS = Counter("testops_auth_requests_total", "Authentication outcomes", ["outcome"], registry=REGISTRY)
CI_GATES = Counter("testops_ci_quality_gates_total", "CI quality gate outcomes", ["status"], registry=REGISTRY)

METRIC_CONTRACT = {
    "testops_api_requests_total": ("method", "route", "status"),
    "testops_api_request_duration_seconds": ("method", "route"),
    "testops_runs_total": ("status", "source"),
    "testops_run_duration_seconds": ("status",),
    "testops_plan_runs_total": ("status", "source"),
    "testops_queue_depth": ("queue",),
    "testops_workers": ("status",),
    "testops_stale_recoveries_total": ("kind", "result"),
    "testops_execution_errors_total": ("error_code",),
    "testops_artifact_operations_total": ("operation", "result"),
    "testops_secret_configuration_errors_total": ("error_code",),
    "testops_auth_requests_total": ("outcome",),
    "testops_ci_quality_gates_total": ("status",),
}


def new_request_id(candidate: str | None = None) -> str:
    return candidate if candidate and _REQUEST_ID_RE.fullmatch(candidate) else uuid4().hex


def set_request_context(**fields: str | None) -> Any:
    current = {key: value for key, value in fields.items() if value}
    return _request_context.set(current)


def reset_request_context(token: Any) -> None:
    _request_context.reset(token)


def correlation_fields() -> dict[str, str]:
    return dict(_request_context.get() or {})


def _redact(value: Any, key: str | None = None) -> Any:
    if key and _SENSITIVE_KEY_RE.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return _SENSITIVE_VALUE_RE.sub(lambda match: match.group(1).split("=")[0] + "=[REDACTED]", value)
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
            **correlation_fields(),
        }
        extra = getattr(record, "structured", None)
        if isinstance(extra, dict):
            payload.update(_redact(extra))
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


_configured = False


def configure_structured_logging() -> None:
    global _configured
    if _configured:
        return
    logger = logging.getLogger("testops.events")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    _configured = True


def log_event(event: str, **fields: Any) -> None:
    configure_structured_logging()
    logging.getLogger("testops.events").info(event, extra={"structured": {"event": event, **fields}})


def observe_api(method: str, route: str, status: int, duration_seconds: float) -> None:
    API_REQUESTS.labels(method=method, route=route, status=str(status)).inc()
    API_DURATION.labels(method=method, route=route).observe(duration_seconds)


def observe_run(status: str, source: str | None, duration_seconds: float | None = None) -> None:
    RUNS.labels(status=status, source=source or "api").inc()
    if duration_seconds is not None:
        RUN_DURATION.labels(status=status).observe(max(0.0, duration_seconds))


def observe_plan_run(status: str, source: str | None) -> None:
    PLAN_RUNS.labels(status=status, source=source or "api").inc()


def record_error(error_code: str | None) -> None:
    if error_code:
        EXECUTION_ERRORS.labels(error_code=error_code).inc()


def render_metrics() -> bytes:
    return generate_latest(REGISTRY)


def refresh_worker_metrics(rows: list[tuple[str, int]], stale_seconds: int) -> None:
    now = time.time()
    counts = {"online": 0, "offline": 0, "stale": 0}
    for status, timestamp in rows:
        if now - timestamp > stale_seconds:
            counts["stale"] += 1
        else:
            counts[status if status in {"online", "offline"} else "offline"] += 1
    for status, count in counts.items():
        WORKERS.labels(status=status).set(count)


def set_queue_depth(queue: str, depth: int) -> None:
    QUEUE_DEPTH.labels(queue=queue).set(max(0, depth))


def record_artifact(operation: str, result: str) -> None:
    ARTIFACT_OPERATIONS.labels(operation=operation, result=result).inc()


def record_secret_error(error_code: str) -> None:
    SECRET_ERRORS.labels(error_code=error_code).inc()


def record_auth(outcome: str) -> None:
    AUTH_REQUESTS.labels(outcome=outcome).inc()


def record_ci_gate(status: str) -> None:
    CI_GATES.labels(status=status).inc()
