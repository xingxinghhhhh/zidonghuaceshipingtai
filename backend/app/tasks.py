import threading

from celery import Celery
from redis import Redis

from .config import get_settings

settings = get_settings()
celery_app = Celery("testops", broker=settings.celery_broker_url, backend=settings.celery_result_backend)
celery_app.conf.update(
    task_default_queue="testops.api",
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "recover-stale-runs": {
            "task": "testops.recover_stale_runs",
            "schedule": float(settings.worker_heartbeat_interval_seconds),
        }
    },
)


def assert_broker_available() -> None:
    try:
        Redis.from_url(settings.celery_broker_url, socket_connect_timeout=1, socket_timeout=1).ping()
    except Exception as exc:
        from fastapi import HTTPException

        raise HTTPException(status_code=503, detail="required execution dependency is unavailable") from exc


def _heartbeat_loop(run_id: str, attempt_id: str, worker_id: str, lease_id: str, stop: threading.Event) -> None:
    from .db import SessionLocal
    from .execution import heartbeat_attempt

    interval = max(1, settings.worker_heartbeat_interval_seconds)
    while not stop.wait(interval):
        db = SessionLocal()
        try:
            if not heartbeat_attempt(db, run_id, attempt_id, worker_id, lease_id):
                return
        finally:
            db.close()


def _fail_claimed_task(run_id: str, attempt_id: str, worker_id: str, lease_id: str, error_code: str) -> None:
    from .db import SessionLocal
    from .execution import _mark_infra_error
    from .models import TestAttempt, TestRun

    db = SessionLocal()
    try:
        run = db.get(TestRun, run_id)
        attempt = db.get(TestAttempt, attempt_id)
        if run is not None and attempt is not None:
            _mark_infra_error(db, run, attempt, error_code, worker_id=worker_id, lease_id=lease_id)
    finally:
        db.close()


@celery_app.task(name="testops.execute_run", acks_late=True)  # type: ignore[untyped-decorator]
def execute_run_task(run_id: str) -> None:
    from .db import SessionLocal
    from .execution import claim_run, execute_run

    worker_id = settings.worker_id
    db = SessionLocal()
    claimed = claim_run(db, run_id, worker_id)
    if claimed is None:
        db.close()
        return
    run, attempt, lease_id = claimed
    stop = threading.Event()
    heartbeat = threading.Thread(target=_heartbeat_loop, args=(run.id, attempt.id, worker_id, lease_id, stop), daemon=True)
    heartbeat.start()
    try:
        from worker.app.container_runtime import TaskContainerRuntime

        execute_run(db, run, attempt, worker_id=worker_id, lease_id=lease_id, request_runner=TaskContainerRuntime().run)
    except Exception:
        db.rollback()
        _fail_claimed_task(run.id, attempt.id, worker_id, lease_id, "worker_exception")
        raise
    finally:
        stop.set()
        heartbeat.join(timeout=max(1, settings.worker_heartbeat_interval_seconds))
        db.close()


@celery_app.task(name="testops.recover_stale_runs")  # type: ignore[untyped-decorator]
def recover_stale_runs_task() -> int:
    from .db import SessionLocal
    from .execution import recover_stale_runs

    db = SessionLocal()
    try:
        return recover_stale_runs(db)
    finally:
        db.close()
