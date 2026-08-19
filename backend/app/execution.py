import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Artifact, Environment, TestAttempt, TestCaseVersion, TestRun, WorkerRecord
from .observability import log_event, observe_run, record_artifact, record_error
from .redaction import redact_json_bytes, redact_text, redact_value
from .schemas import ApiCaseV1, ApiCaseV2
from .state_machine import TERMINAL_STATES, transition
from .storage import store
from .variables import ResolvedCase, VariableResolutionError, resolve_case_v2


@dataclass(frozen=True)
class RequestResult:
    status: str
    error_code: str | None
    response: dict[str, Any]


RequestCase = ApiCaseV1 | ApiCaseV2 | ResolvedCase
RequestRunner = Callable[[RequestCase, str, int], RequestResult]
REQUIRED_ARTIFACT_KINDS = frozenset({"result.json", "request-response.json", "junit.xml", "execution.log"})


def _utc() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _artifact(db: Session, run: TestRun, attempt: TestAttempt, kind: str, content: bytes, content_type: str) -> None:
    if kind not in REQUIRED_ARTIFACT_KINDS:
        raise ValueError("unsupported artifact kind")
    digest = sha256(content).hexdigest()
    object_key = f"projects/{run.project_id}/runs/{run.id}/attempts/{attempt.id}/{kind}/{digest}"
    try:
        stored = store.put(object_key, content, content_type)
    except Exception:
        record_artifact("put", "failure")
        raise
    record_artifact("put", "success")
    existing = db.scalar(select(Artifact).where(Artifact.attempt_id == attempt.id, Artifact.kind == kind))
    if existing is not None:
        if existing.object_key != stored.object_key or existing.sha256 != stored.sha256 or existing.byte_size != stored.byte_size:
            raise RuntimeError("artifact metadata conflicts with an existing artifact")
        return
    db.add(
        Artifact(
            attempt_id=attempt.id,
            kind=kind,
            object_key=stored.object_key,
            sha256=stored.sha256,
            byte_size=stored.byte_size,
            content_type=stored.content_type,
        )
    )


def _direct_request(case: RequestCase, request_url: str, timeout_seconds: int) -> RequestResult:
    secret_values = case.secret_values if isinstance(case, ResolvedCase) else ()
    request_case = case.case if isinstance(case, ResolvedCase) else case
    try:
        with httpx.Client(timeout=min(request_case.timeout_seconds, timeout_seconds)) as client:
            response = client.request(request_case.method, request_url, params=request_case.query, headers=request_case.headers, json=request_case.body)
        response_body: Any = response.text[:10000]
        try:
            response_body = response.json()
        except ValueError:
            pass
        response_record = redact_value({"status_code": response.status_code, "headers": dict(response.headers), "body": response_body}, secret_values)
        for assertion in request_case.assertions:
            if assertion.type == "status_code" and response.status_code != assertion.expected:
                return RequestResult("failed", "assertion_failed", response_record)
        return RequestResult("passed", None, response_record)
    except httpx.TimeoutException:
        return RequestResult("timeout", "request_timeout", {"error": "request timeout"})
    except httpx.HTTPError as exc:
        return RequestResult("infra_error", "environment_error", {"error": type(exc).__name__})
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        return RequestResult("infra_error", "worker_exception", {"error": type(exc).__name__})


def _is_owned(db: Session, run: TestRun, attempt: TestAttempt, worker_id: str, lease_id: str) -> bool:
    db.refresh(run)
    db.refresh(attempt)
    return (
        run.status in {"leased", "running", "finalizing"}
        and attempt.status in {"leased", "running", "finalizing"}
        and attempt.worker_id == worker_id
        and attempt.lease_id == lease_id
    )


def _mark_infra_error(
    db: Session,
    run: TestRun,
    attempt: TestAttempt,
    error_code: str,
    *,
    worker_id: str | None = None,
    lease_id: str | None = None,
) -> bool:
    db.refresh(run)
    db.refresh(attempt)
    if worker_id is not None and lease_id is not None and not _is_owned(db, run, attempt, worker_id, lease_id):
        return False
    if run.status in TERMINAL_STATES or run.status not in {"created", "queued", "leased", "running", "finalizing"}:
        return False
    run.status = transition(run.status, "infra_error")
    attempt.status = "infra_error"
    attempt.error_code = error_code
    attempt.finished_at = _utc()
    attempt.heartbeat_at = _utc()
    run.finished_at = _utc()
    db.commit()
    record_error(error_code)
    observe_run("infra_error", run.source)
    log_event("run_finished", run_id=run.id, attempt_id=attempt.id, status="infra_error", error_code=error_code, worker_id=worker_id)
    return True


def claim_run(db: Session, run_id: str, worker_id: str) -> tuple[TestRun, TestAttempt, str] | None:
    """Atomically lease a queued run so duplicate Celery deliveries cannot execute it twice."""

    run = db.query(TestRun).with_for_update().filter(TestRun.id == run_id).first()
    if run is None:
        db.rollback()
        return None
    attempt = db.query(TestAttempt).with_for_update().filter(TestAttempt.run_id == run.id).order_by(TestAttempt.attempt_number.desc()).first()
    if attempt is None or run.status != "queued" or attempt.status != "queued":
        db.rollback()
        return None
    lease_id = str(uuid4())
    now = _utc()
    run.status = transition(run.status, "leased")
    attempt.status = "leased"
    attempt.worker_id = worker_id
    attempt.lease_id = lease_id
    attempt.leased_at = now
    attempt.heartbeat_at = now
    worker = db.scalar(select(WorkerRecord).where(WorkerRecord.worker_id == worker_id))
    if worker is None:
        db.add(WorkerRecord(worker_id=worker_id, protocol_version="worker-v1", capabilities_json='["api"]', last_heartbeat=now))
    else:
        worker.status = "online"
        worker.last_heartbeat = now
    db.commit()
    return run, attempt, lease_id


def heartbeat_attempt(db: Session, run_id: str, attempt_id: str, worker_id: str, lease_id: str) -> bool:
    run = db.get(TestRun, run_id)
    attempt = db.get(TestAttempt, attempt_id)
    if run is None or attempt is None or not _is_owned(db, run, attempt, worker_id, lease_id):
        db.rollback()
        return False
    now = _utc()
    attempt.heartbeat_at = now
    worker = db.scalar(select(WorkerRecord).where(WorkerRecord.worker_id == worker_id))
    if worker is not None:
        worker.status = "online"
        worker.last_heartbeat = now
    db.commit()
    return True


def recover_stale_runs(db: Session) -> int:
    """Fail runs whose leased attempt stopped heartbeating instead of leaving them running forever."""

    cutoff = _utc() - timedelta(seconds=get_settings().worker_lease_seconds)
    attempts = db.query(TestAttempt).filter(TestAttempt.status.in_(["leased", "running"])).all()
    recovered = 0
    for attempt in attempts:
        heartbeat_at = attempt.heartbeat_at or attempt.leased_at
        if heartbeat_at is not None:
            heartbeat_at = _aware(heartbeat_at)
        if heartbeat_at is None or heartbeat_at >= cutoff:
            continue
        run = db.get(TestRun, attempt.run_id)
        if run is None or run.status in TERMINAL_STATES:
            continue
        if run.status in {"leased", "running"}:
            run.status = transition(run.status, "infra_error")
            attempt.status = "infra_error"
            attempt.error_code = "worker_lost"
            attempt.finished_at = _utc()
            attempt.heartbeat_at = _utc()
            run.finished_at = _utc()
            recovered += 1
            record_error("worker_lost")
            observe_run("infra_error", run.source)
            log_event("run_finished", run_id=run.id, attempt_id=attempt.id, status="infra_error", error_code="worker_lost", worker_id=attempt.worker_id)
    if recovered:
        db.commit()
    return recovered


def execute_run(
    db: Session,
    run: TestRun,
    attempt: TestAttempt,
    worker_id: str = "inline-worker",
    lease_id: str | None = None,
    request_runner: RequestRunner | None = None,
) -> TestRun:
    if lease_id is None:
        lease_id = str(uuid4())
    if run.status == "queued":
        now = _utc()
        run.status = transition(run.status, "leased")
        attempt.status = "leased"
        attempt.worker_id = worker_id
        attempt.lease_id = lease_id
        attempt.leased_at = now
        attempt.heartbeat_at = now
        db.commit()
    elif run.status != "leased" or attempt.status != "leased" or attempt.worker_id != worker_id or attempt.lease_id != lease_id:
        return run

    run.status = transition(run.status, "running")
    attempt.status = "running"
    attempt.started_at = _utc()
    attempt.heartbeat_at = _utc()
    db.commit()

    env = db.get(Environment, run.environment_id)
    version = db.get(TestCaseVersion, run.test_case_version_id)
    if env is None or version is None or not env.enabled:
        _mark_infra_error(db, run, attempt, "environment_error", worker_id=worker_id, lease_id=lease_id)
        return run

    started = time.monotonic()
    request_record: dict[str, Any] = {}
    response_record: dict[str, Any] = {}
    secret_values: tuple[str, ...] = ()
    outcome = "passed"
    error_code: str | None = None
    try:
        if version.schema_version == "api-case-v2":
            raw_case = ApiCaseV2.model_validate(json.loads(version.payload_json))
            resolved_case = resolve_case_v2(db, run, attempt, env, raw_case)
            case: RequestCase = resolved_case
            request_case = resolved_case.case
            secret_values = resolved_case.secret_values
        else:
            case = ApiCaseV1.model_validate(json.loads(version.payload_json))
            request_case = case
        request_url = f"{env.base_url.rstrip('/')}/{request_case.url.lstrip('/')}"
        request_record = {"method": request_case.method, "url": request_url, "query": request_case.query, "body": request_case.body, "headers": request_case.headers}
        request_result = request_runner(case, request_url, run.timeout_seconds) if request_runner else _direct_request(case, request_url, run.timeout_seconds)
        outcome = request_result.status
        error_code = request_result.error_code
        response_record = request_result.response
    except VariableResolutionError as exc:
        outcome = "infra_error"
        error_code = exc.error_code
        response_record = {"error": exc.error_code}
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        outcome = "infra_error"
        error_code = "worker_exception"
        response_record = {"error": type(exc).__name__}

    duration_ms = round((time.monotonic() - started) * 1000, 2)
    result = {
        "schema_version": "result-v1", "run_id": run.id, "attempt_id": attempt.id,
        "status": outcome, "error_code": error_code, "duration_ms": duration_ms,
        "request": redact_value(request_record, secret_values), "response": redact_value(response_record, secret_values),
        "executor_kind": run.executor_kind, "worker_id": worker_id,
    }
    failures = 1 if outcome != "passed" else 0
    junit = '<?xml version="1.0" encoding="UTF-8"?>' + f'<testsuite tests="1" failures="{failures}">' + f'<testcase classname="{version.schema_version}" name="{run.id}">' + (f'<failure message="{error_code or outcome}" />' if failures else "") + "</testcase></testsuite>"
    junit = redact_text(junit, secret_values)
    log = redact_json_bytes({"event": "api_execution", "status": outcome, "error_code": error_code, "duration_ms": duration_ms}, secret_values)
    if not _is_owned(db, run, attempt, worker_id, lease_id):
        return run
    run.status = transition(run.status, "finalizing")
    attempt.status = "finalizing"
    db.commit()
    required_artifacts = (
        ("result.json", redact_json_bytes(result, secret_values), "application/json"),
        ("request-response.json", redact_json_bytes({"request": request_record, "response": response_record}, secret_values), "application/json"),
        ("junit.xml", junit.encode(), "application/xml"),
        ("execution.log", log, "text/plain"),
    )
    try:
        for kind, content, content_type in required_artifacts:
            _artifact(db, run, attempt, kind, content, content_type)
        db.flush()
    except (OSError, RuntimeError, ValueError):
        db.rollback()
        if _is_owned(db, run, attempt, worker_id, lease_id):
            run.status = transition(run.status, "evidence_incomplete")
            attempt.status = "evidence_incomplete"
            attempt.error_code = "artifact_write_failed"
            attempt.finished_at = _utc()
            attempt.heartbeat_at = _utc()
            run.finished_at = _utc()
            db.commit()
            record_error("artifact_write_failed")
            observe_run("evidence_incomplete", run.source)
            log_event("run_finished", run_id=run.id, attempt_id=attempt.id, status="evidence_incomplete", error_code="artifact_write_failed", worker_id=worker_id)
        return run
    if not _is_owned(db, run, attempt, worker_id, lease_id):
        db.rollback()
        return run
    final_status = outcome if outcome in TERMINAL_STATES else "infra_error"
    run.status = transition(run.status, final_status)
    attempt.status = final_status
    attempt.error_code = error_code
    attempt.finished_at = _utc()
    attempt.heartbeat_at = _utc()
    run.finished_at = _utc()
    db.commit()
    record_error(error_code)
    observe_run(final_status, run.source, duration_seconds=duration_ms / 1000)
    log_event("run_finished", run_id=run.id, attempt_id=attempt.id, status=final_status, error_code=error_code, worker_id=worker_id, duration_ms=duration_ms)
    return run


def register_worker(db: Session, worker_id: str, protocol_version: str, capabilities: list[str]) -> WorkerRecord:
    record = db.scalar(select(WorkerRecord).where(WorkerRecord.worker_id == worker_id))
    if record is None:
        record = WorkerRecord(worker_id=worker_id, protocol_version=protocol_version, capabilities_json=json.dumps(capabilities))
        db.add(record)
    else:
        record.protocol_version = protocol_version
        record.capabilities_json = json.dumps(capabilities)
        record.status = "online"
        record.last_heartbeat = _utc()
    db.commit()
    log_event("worker_registered", worker_id=worker_id, protocol_version=protocol_version)
    return record
