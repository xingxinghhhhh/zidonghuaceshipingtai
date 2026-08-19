"""Project-scoped operator diagnostics built from existing execution records."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any, cast

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .config import get_settings
from .observability import refresh_worker_metrics, set_queue_depth


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def project_summary(db: Session, project_id: str) -> dict[str, Any]:
    runs = db.scalars(select(models.TestRun).where(models.TestRun.project_id == project_id)).all()
    plan_runs = db.scalars(select(models.PlanRun).where(models.PlanRun.project_id == project_id)).all()
    attempts = db.scalars(select(models.TestAttempt).join(models.TestRun, models.TestRun.id == models.TestAttempt.run_id).where(models.TestRun.project_id == project_id)).all()
    errors = Counter(attempt.error_code for attempt in attempts if attempt.error_code)
    workers = db.scalars(select(models.WorkerRecord)).all()
    stale_seconds = get_settings().worker_lease_seconds
    now = datetime.now(timezone.utc)
    worker_counts = Counter("stale" if (now - (_utc(worker.last_heartbeat) or now)).total_seconds() > stale_seconds else worker.status for worker in workers)
    queue_depth = 0
    try:
        from redis import Redis

        queue_depth = cast(int, Redis.from_url(get_settings().celery_broker_url, socket_connect_timeout=1, socket_timeout=1).llen("testops.api"))
    except (OSError, RedisError):
        queue_depth = -1
    set_queue_depth("testops.api", queue_depth)
    refresh_worker_metrics([(worker.status, int((_utc(worker.last_heartbeat) or now).timestamp())) for worker in workers], stale_seconds)
    return {
        "generated_at": now,
        "project_id": project_id,
        "runs_by_status": dict(Counter(run.status for run in runs)),
        "plan_runs_by_status": dict(Counter(run.status for run in plan_runs)),
        "workers": {status: worker_counts.get(status, 0) for status in ("online", "offline", "stale")},
        "queue_depth": queue_depth,
        "recent_errors": [{"error_code": code, "count": count} for code, count in errors.most_common(20)],
    }


def project_failures(db: Session, project_id: str, error_code: str | None, limit: int) -> list[dict[str, Any]]:
    attempts = db.scalars(select(models.TestAttempt).join(models.TestRun, models.TestRun.id == models.TestAttempt.run_id).where(models.TestRun.project_id == project_id).order_by(models.TestAttempt.finished_at.desc().nullslast()).limit(min(limit, 100))).all()
    result: list[dict[str, Any]] = []
    for attempt in attempts:
        run = db.get(models.TestRun, attempt.run_id)
        if run is None or (error_code and attempt.error_code != error_code) or (attempt.status == "passed" and not attempt.error_code):
            continue
        result.append({"run_id": run.id, "attempt_id": attempt.id, "attempt_number": attempt.attempt_number, "status": attempt.status, "error_code": attempt.error_code, "worker_id": attempt.worker_id, "started_at": attempt.started_at, "finished_at": attempt.finished_at})
    return result


def run_diagnostics(db: Session, run: models.TestRun) -> dict[str, Any]:
    attempts = db.scalars(select(models.TestAttempt).where(models.TestAttempt.run_id == run.id).order_by(models.TestAttempt.attempt_number)).all()
    latest = attempts[-1] if attempts else None
    stage = run.status
    if latest is not None and run.status not in {"passed", "failed", "timeout", "cancelled", "infra_error", "evidence_incomplete"}:
        stage = latest.status
    return {
        "run_id": run.id, "project_id": run.project_id, "status": run.status, "stage": stage,
        "current_error_code": latest.error_code if latest else None,
        "attempts": [{"attempt_id": a.id, "attempt_number": a.attempt_number, "status": a.status, "worker_id": a.worker_id, "error_code": a.error_code, "started_at": a.started_at, "finished_at": a.finished_at, "heartbeat_at": a.heartbeat_at} for a in attempts],
        "artifact_count": sum(db.query(models.Artifact).filter(models.Artifact.attempt_id == a.id).count() for a in attempts),
    }
