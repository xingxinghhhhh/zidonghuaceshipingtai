"""Test plan versioning, serial orchestration, and parent result aggregation."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Literal, cast
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .audit import record
from .config import get_settings
from .execution import execute_run
from .observability import log_event, observe_plan_run
from .schemas import (
    PlanGateFailure,
    PlanItemOut,
    PlanQualityGateOut,
    PlanRunItemOut,
    PlanRunOut,
    RunOut,
    TestPlanOut,
    TestPlanVersionOut,
)

ACTIVE_RUN_STATES = frozenset({"created", "queued", "leased", "running", "finalizing"})
CHILD_TERMINAL_STATES = frozenset({"passed", "failed", "timeout", "cancelled", "infra_error", "evidence_incomplete"})
FAILURE_PRIORITY = ("evidence_incomplete", "infra_error", "timeout", "failed", "cancelled")


def now() -> datetime:
    return datetime.now(timezone.utc)


def plan_content_hash(db: Session, version: models.TestPlanVersion) -> str:
    items = db.query(models.PlanItem).filter(models.PlanItem.plan_version_id == version.id).order_by(models.PlanItem.ordinal).all()
    content = [
        {
            "ordinal": item.ordinal,
            "test_case_version_id": item.test_case_version_id,
            "enabled": item.enabled,
        }
        for item in items
    ]
    return hashlib.sha256(json.dumps(content, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def serialize_plan_item(item: models.PlanItem) -> PlanItemOut:
    return PlanItemOut(
        id=item.id,
        plan_version_id=item.plan_version_id,
        ordinal=item.ordinal,
        test_case_version_id=item.test_case_version_id,
        enabled=item.enabled,
        created_at=item.created_at,
    )


def serialize_plan_version(db: Session, version: models.TestPlanVersion) -> TestPlanVersionOut:
    items = db.query(models.PlanItem).filter(models.PlanItem.plan_version_id == version.id).order_by(models.PlanItem.ordinal).all()
    return TestPlanVersionOut(
        id=version.id,
        test_plan_id=version.test_plan_id,
        version=version.version,
        status=cast(Literal["draft", "published"], version.status),
        content_hash=version.content_hash,
        created_at=version.created_at,
        published_at=version.published_at,
        items=[serialize_plan_item(item) for item in items],
    )


def serialize_plan(db: Session, plan: models.TestPlan) -> TestPlanOut:
    versions = db.query(models.TestPlanVersion).filter(models.TestPlanVersion.test_plan_id == plan.id).order_by(models.TestPlanVersion.version).all()
    return TestPlanOut(
        id=plan.id,
        project_id=plan.project_id,
        name=plan.name,
        created_at=plan.created_at,
        versions=[serialize_plan_version(db, version) for version in versions],
    )


def _latest_attempt(db: Session, run_id: str) -> models.TestAttempt | None:
    return db.query(models.TestAttempt).filter(models.TestAttempt.run_id == run_id).order_by(models.TestAttempt.attempt_number.desc()).first()


def serialize_plan_run(
    db: Session,
    plan_run: models.PlanRun,
    run_serializer: Callable[[Session, models.TestRun], RunOut] | None = None,
) -> PlanRunOut:
    rows = db.query(models.PlanRunItem).filter(models.PlanRunItem.plan_run_id == plan_run.id).all()
    item_map = {item.id: item for item in db.query(models.PlanItem).filter(models.PlanItem.plan_version_id == plan_run.plan_version_id).all()}
    output: list[PlanRunItemOut] = []
    for row in sorted(rows, key=lambda current: item_map[current.plan_item_id].ordinal):
        item = item_map[row.plan_item_id]
        child = db.get(models.TestRun, row.test_run_id) if row.test_run_id else None
        attempt = _latest_attempt(db, child.id) if child else None
        output.append(
            PlanRunItemOut(
                id=row.id,
                plan_item_id=row.plan_item_id,
                ordinal=item.ordinal,
                test_case_version_id=item.test_case_version_id,
                enabled=item.enabled,
                status=row.status,
                test_run_id=row.test_run_id,
                run=run_serializer(db, child) if child is not None and run_serializer is not None else None,
                error_code=attempt.error_code if attempt else None,
            )
        )
    return PlanRunOut(
        id=plan_run.id,
        project_id=plan_run.project_id,
        plan_version_id=plan_run.plan_version_id,
        environment_id=plan_run.environment_id,
        status=plan_run.status,
        idempotency_key=plan_run.idempotency_key,
        requested_by=plan_run.requested_by,
        executor_kind=plan_run.executor_kind,
        source=plan_run.source,
        ref=plan_run.ref,
        commit=plan_run.commit,
        created_at=plan_run.created_at,
        updated_at=plan_run.updated_at,
        finished_at=plan_run.finished_at,
        items=output,
    )


def plan_quality_gate(db: Session, plan_run: models.PlanRun) -> PlanQualityGateOut:
    rows = db.query(models.PlanRunItem).filter(models.PlanRunItem.plan_run_id == plan_run.id).all()
    item_map = {item.id: item for item in db.query(models.PlanItem).filter(models.PlanItem.plan_version_id == plan_run.plan_version_id).all()}
    failures: list[PlanGateFailure] = []
    counts = {"passed": 0, "failed": 0, "cancelled": 0}
    pending = False
    for row in rows:
        child = db.get(models.TestRun, row.test_run_id) if row.test_run_id else None
        status = child.status if child is not None else row.status
        latest_attempt = _latest_attempt(db, child.id) if child is not None else None
        error_code = latest_attempt.error_code if latest_attempt is not None else None
        if status in ACTIVE_RUN_STATES or status == "pending":
            pending = True
        elif status in {"passed", "skipped"}:
            counts["passed"] += 1
        else:
            if status == "cancelled":
                counts["cancelled"] += 1
            else:
                counts["failed"] += 1
            item = item_map[row.plan_item_id]
            failures.append(PlanGateFailure(plan_item_id=item.id, ordinal=item.ordinal, test_run_id=row.test_run_id, status=status, error_code=error_code))
    if pending:
        return PlanQualityGateOut(plan_run_id=plan_run.id, plan_status=plan_run.status, status="pending", reason="run_in_progress", total=len(rows), **counts, failures=failures)
    if not failures:
        return PlanQualityGateOut(plan_run_id=plan_run.id, plan_status=plan_run.status, status="passed", reason="passed", total=len(rows), **counts, failures=[])
    for status in FAILURE_PRIORITY:
        if any(failure.status == status for failure in failures):
            reason = "assertion_failed" if status == "failed" else status
            break
    else:
        reason = "run_failed"
    return PlanQualityGateOut(plan_run_id=plan_run.id, plan_status=plan_run.status, status="failed", reason=reason, total=len(rows), **counts, failures=failures)


def _sync_child_statuses(db: Session, rows: list[models.PlanRunItem]) -> None:
    for row in rows:
        if row.test_run_id is None:
            continue
        child = db.get(models.TestRun, row.test_run_id)
        if child is None:
            row.status = "infra_error"
            row.finished_at = now()
        elif child.status in CHILD_TERMINAL_STATES:
            row.status = child.status
            row.finished_at = child.finished_at or now()
        else:
            row.status = "running"


def _finish_plan(db: Session, plan_run: models.PlanRun, rows: list[models.PlanRunItem]) -> None:
    if any(row.status in {"pending", "running"} for row in rows):
        return
    previous_status = plan_run.status
    if plan_run.status == "cancelled" or any(row.status == "cancelled" for row in rows):
        plan_run.status = "cancelled"
    elif all(row.status in {"passed", "skipped"} for row in rows):
        plan_run.status = "passed"
    else:
        plan_run.status = "failed"
    plan_run.finished_at = now()
    plan_run.lease_id = None
    plan_run.heartbeat_at = now()
    if previous_status not in CHILD_TERMINAL_STATES:
        observe_plan_run(plan_run.status, plan_run.source)
        log_event("plan_run_finished", plan_run_id=plan_run.id, status=plan_run.status)


def _prepare_next_child(db: Session, plan_run_id: str) -> str | None:
    plan_run = db.query(models.PlanRun).with_for_update().filter(models.PlanRun.id == plan_run_id).first()
    if plan_run is None:
        return None
    version = db.get(models.TestPlanVersion, plan_run.plan_version_id)
    if version is None:
        plan_run.status = "failed"
        plan_run.finished_at = now()
        db.commit()
        return None
    rows = db.query(models.PlanRunItem).filter(models.PlanRunItem.plan_run_id == plan_run.id).all()
    _sync_child_statuses(db, rows)
    plan_run.heartbeat_at = now()
    if plan_run.status == "cancelled":
        for row in rows:
            if row.test_run_id is None and row.status == "pending":
                row.status = "cancelled"
                row.finished_at = now()
        _finish_plan(db, plan_run, rows)
        db.commit()
        return None
    if any(row.test_run_id is not None and row.status in ACTIVE_RUN_STATES for row in rows):
        plan_run.status = "running"
        db.commit()
        return None
    plan_items = {item.id: item for item in db.query(models.PlanItem).filter(models.PlanItem.plan_version_id == version.id).all()}
    for row in sorted(rows, key=lambda current: plan_items[current.plan_item_id].ordinal):
        item = plan_items[row.plan_item_id]
        if row.test_run_id is not None or row.status != "pending":
            continue
        if not item.enabled:
            row.status = "skipped"
            row.finished_at = now()
            continue
        child = models.TestRun(
            project_id=plan_run.project_id,
            environment_id=plan_run.environment_id,
            test_case_version_id=item.test_case_version_id,
            status="queued",
            idempotency_key=f"plan:{plan_run.id}:item:{item.id}",
            requested_by=plan_run.requested_by,
            executor_kind=plan_run.executor_kind,
            source=plan_run.source,
            ref=plan_run.ref,
            commit=plan_run.commit,
        )
        db.add(child)
        db.flush()
        db.add(models.TestAttempt(run_id=child.id, attempt_number=1, status="queued"))
        row.test_run_id = child.id
        row.status = "running"
        plan_run.status = "running"
        plan_run.lease_id = str(uuid4())
        record(
            db,
            actor=plan_run.requested_by,
            actor_user_id=plan_run.requested_by_user_id,
            action="run.created",
            resource_type="run",
            resource_id=child.id,
            project_id=plan_run.project_id,
            metadata={"plan_run_id": plan_run.id, "plan_item_id": item.id, "idempotency_key": child.idempotency_key},
        )
        db.commit()
        return child.id
    _finish_plan(db, plan_run, rows)
    db.commit()
    return None


def advance_plan_run(plan_run_id: str) -> None:
    """Create at most one next child and hand it to the existing Run executor."""

    child_id = _prepare_next_child_from_new_session(plan_run_id)
    if child_id is None:
        return
    if get_settings().execution_mode == "celery":
        from .tasks import execute_run_task

        try:
            execute_run_task.delay(child_id)
        except Exception:  # noqa: BLE001 - broker clients expose several exception types
            mark_child_queue_failure(child_id)


def _prepare_next_child_from_new_session(plan_run_id: str) -> str | None:
    from .db import SessionLocal

    db = SessionLocal()
    try:
        return _prepare_next_child(db, plan_run_id)
    finally:
        db.close()


def run_plan_inline(plan_run_id: str) -> None:
    """Execute a plan synchronously for the local/test execution mode."""

    from .db import SessionLocal

    while True:
        db = SessionLocal()
        try:
            child_id = _prepare_next_child(db, plan_run_id)
            if child_id is None:
                return
            child = db.get(models.TestRun, child_id)
            attempt = _latest_attempt(db, child_id)
            if child is None or attempt is None:
                return
            execute_run(db, child, attempt)
        finally:
            db.close()


def mark_child_queue_failure(child_id: str) -> None:
    from .db import SessionLocal

    db = SessionLocal()
    try:
        child = db.get(models.TestRun, child_id)
        if child is None or child.status in CHILD_TERMINAL_STATES:
            return
        child.status = "infra_error"
        child.finished_at = now()
        attempt = _latest_attempt(db, child.id)
        if attempt is not None:
            attempt.status = "infra_error"
            attempt.error_code = "queue_unavailable"
            attempt.finished_at = now()
        db.commit()
    finally:
        db.close()


def plan_run_id_for_child(child_id: str) -> str | None:
    from .db import SessionLocal

    db = SessionLocal()
    try:
        row = db.scalar(select(models.PlanRunItem).where(models.PlanRunItem.test_run_id == child_id))
        return row.plan_run_id if row is not None else None
    finally:
        db.close()


def plan_run_ids_with_recovered_children(db: Session) -> set[str]:
    rows = db.execute(
        select(models.PlanRunItem.plan_run_id)
        .join(models.TestRun, models.TestRun.id == models.PlanRunItem.test_run_id)
        .where(
            models.PlanRunItem.status == "running",
            models.TestRun.status.in_(CHILD_TERMINAL_STATES),
        )
    ).all()
    return {row[0] for row in rows}


def recover_stale_plan_run_ids(db: Session) -> set[str]:
    cutoff = now().timestamp() - get_settings().worker_lease_seconds
    candidates = db.query(models.PlanRun).filter(models.PlanRun.status.in_(["queued", "running"])).all()
    stale: set[str] = set()
    for plan_run in candidates:
        rows = db.query(models.PlanRunItem).filter(models.PlanRunItem.plan_run_id == plan_run.id).all()
        has_active_child = False
        for row in rows:
            if row.test_run_id is None:
                continue
            child = db.get(models.TestRun, row.test_run_id)
            if child is not None and child.status in ACTIVE_RUN_STATES:
                has_active_child = True
                break
        heartbeat = plan_run.heartbeat_at.timestamp() if plan_run.heartbeat_at is not None else 0
        if not has_active_child and heartbeat < cutoff:
            stale.add(plan_run.id)
    return stale
