import json
from datetime import datetime, timezone
from hashlib import sha256

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models
from .audit import record
from .auth import actor_from_headers, require_project
from .config import get_settings
from .db import assert_database_ready, get_db, init_db
from .execution import execute_run, register_worker
from .schemas import (
    ArtifactOut,
    AttemptOut,
    AuditOut,
    EnvironmentCreate,
    EnvironmentOut,
    ProjectCreate,
    ProjectOut,
    RunCreate,
    RunOut,
    TestCaseCreate,
    TestCaseOut,
    TestCaseVersionCreate,
    TestCaseVersionOut,
    WorkerHeartbeat,
    WorkerRegister,
)
from .state_machine import transition
from .storage import ArtifactNotFound, ArtifactStoreError, store
from .tasks import assert_broker_available, execute_run_task

app = FastAPI(title="Enterprise TestOps Platform", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[get_settings().web_origin],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["content-type", "x-actor", "x-role"],
)


@app.on_event("startup")
def startup() -> None:
    init_db()


def now() -> datetime:
    return datetime.now(timezone.utc)


def serialize_env(env: models.Environment) -> EnvironmentOut:
    return EnvironmentOut(id=env.id, project_id=env.project_id, name=env.name, base_url=env.base_url, variables=json.loads(env.variables_json), enabled=env.enabled, created_at=env.created_at)


def serialize_version(version: models.TestCaseVersion) -> TestCaseVersionOut:
    return TestCaseVersionOut(id=version.id, test_case_id=version.test_case_id, version=version.version, schema_version=version.schema_version, payload=json.loads(version.payload_json), created_at=version.created_at)


def serialize_run(db: Session, run: models.TestRun) -> RunOut:
    attempts = db.query(models.TestAttempt).filter(models.TestAttempt.run_id == run.id).order_by(models.TestAttempt.attempt_number).all()
    artifacts = [artifact for attempt in attempts for artifact in db.query(models.Artifact).filter(models.Artifact.attempt_id == attempt.id).all()]
    return RunOut(id=run.id, project_id=run.project_id, environment_id=run.environment_id, test_case_version_id=run.test_case_version_id, status=run.status, idempotency_key=run.idempotency_key, requested_by=run.requested_by, executor_kind=run.executor_kind, timeout_seconds=run.timeout_seconds, created_at=run.created_at, updated_at=run.updated_at, finished_at=run.finished_at, attempts=[AttemptOut(id=a.id, attempt_number=a.attempt_number, status=a.status, worker_id=a.worker_id, lease_id=a.lease_id, leased_at=a.leased_at, heartbeat_at=a.heartbeat_at, error_code=a.error_code, started_at=a.started_at, finished_at=a.finished_at) for a in attempts], artifacts=[ArtifactOut(id=a.id, kind=a.kind, object_key=a.object_key, sha256=a.sha256, byte_size=a.byte_size, content_type=a.content_type, created_at=a.created_at) for a in artifacts])


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> dict[str, str]:
    assert_database_ready(db)
    try:
        store.check()
    except ArtifactStoreError as exc:
        raise HTTPException(status_code=503, detail="artifact storage is unavailable") from exc
    settings = get_settings()
    if settings.execution_mode == "inline":
        return {"status": "ready", "mode": "local"}
    assert_broker_available()
    return {"status": "ready", "mode": "service"}


@app.post("/api/v1/projects", response_model=ProjectOut, status_code=201)
def create_project(payload: ProjectCreate, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> ProjectOut:
    actor, _ = headers
    project = models.Project(name=payload.name, owner_actor=actor)
    db.add(project)
    db.flush()
    record(db, actor=actor, action="project.created", resource_type="project", resource_id=project.id, project_id=project.id)
    db.commit()
    db.refresh(project)
    return ProjectOut(id=project.id, name=project.name, owner_actor=project.owner_actor, created_at=project.created_at)


@app.get("/api/v1/projects/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> ProjectOut:
    actor, role = headers
    project = require_project(db, project_id, actor, role)
    return ProjectOut(id=project.id, name=project.name, owner_actor=project.owner_actor, created_at=project.created_at)


@app.get("/api/v1/projects/{project_id}/audit", response_model=list[AuditOut])
def list_audit(project_id: str, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> list[AuditOut]:
    actor, role = headers
    require_project(db, project_id, actor, role)
    events = db.query(models.AuditEvent).filter(models.AuditEvent.project_id == project_id).order_by(models.AuditEvent.created_at).all()
    return [
        AuditOut(
            id=event.id,
            actor=event.actor,
            action=event.action,
            resource_type=event.resource_type,
            resource_id=event.resource_id,
            metadata=json.loads(event.metadata_json),
            created_at=event.created_at,
        )
        for event in events
    ]


@app.post("/api/v1/projects/{project_id}/environments", response_model=EnvironmentOut, status_code=201)
def create_environment(project_id: str, payload: EnvironmentCreate, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> EnvironmentOut:
    actor, role = headers
    require_project(db, project_id, actor, role)
    env = models.Environment(project_id=project_id, name=payload.name, base_url=payload.base_url, variables_json=json.dumps(payload.variables), enabled=payload.enabled)
    db.add(env)
    db.flush()
    record(db, actor=actor, action="environment.created", resource_type="environment", resource_id=env.id, project_id=project_id)
    db.commit()
    db.refresh(env)
    return serialize_env(env)


@app.post("/api/v1/projects/{project_id}/test-cases", response_model=TestCaseOut, status_code=201)
def create_test_case(project_id: str, payload: TestCaseCreate, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> TestCaseOut:
    actor, role = headers
    require_project(db, project_id, actor, role)
    case = models.TestCase(project_id=project_id, name=payload.name)
    db.add(case)
    db.flush()
    version = models.TestCaseVersion(test_case_id=case.id, version=1, payload_json=payload.payload.model_dump_json())
    db.add(version)
    db.flush()
    record(db, actor=actor, action="test_case.created", resource_type="test_case", resource_id=case.id, project_id=project_id)
    db.commit()
    db.refresh(case)
    db.refresh(version)
    return TestCaseOut(id=case.id, project_id=case.project_id, name=case.name, versions=[serialize_version(version)], created_at=case.created_at)


@app.post("/api/v1/test-cases/{test_case_id}/versions", response_model=TestCaseVersionOut, status_code=201)
def create_case_version(test_case_id: str, payload: TestCaseVersionCreate, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> TestCaseVersionOut:
    actor, role = headers
    case = db.get(models.TestCase, test_case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="test case not found")
    require_project(db, case.project_id, actor, role)
    latest = db.query(models.TestCaseVersion).filter(models.TestCaseVersion.test_case_id == test_case_id).order_by(models.TestCaseVersion.version.desc()).first()
    version = models.TestCaseVersion(test_case_id=test_case_id, version=(latest.version + 1 if latest else 1), payload_json=payload.payload.model_dump_json())
    db.add(version)
    db.flush()
    record(db, actor=actor, action="test_case_version.created", resource_type="test_case_version", resource_id=version.id, project_id=case.project_id)
    db.commit()
    db.refresh(version)
    return serialize_version(version)


@app.get("/api/v1/test-cases/{test_case_id}", response_model=TestCaseOut)
def get_test_case(test_case_id: str, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> TestCaseOut:
    actor, role = headers
    case = db.get(models.TestCase, test_case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="test case not found")
    require_project(db, case.project_id, actor, role)
    versions = db.query(models.TestCaseVersion).filter(models.TestCaseVersion.test_case_id == case.id).order_by(models.TestCaseVersion.version).all()
    return TestCaseOut(id=case.id, project_id=case.project_id, name=case.name, versions=[serialize_version(v) for v in versions], created_at=case.created_at)


def _background_execute(run_id: str, attempt_id: str) -> None:
    from .db import SessionLocal

    db = SessionLocal()
    try:
        run = db.get(models.TestRun, run_id)
        attempt = db.get(models.TestAttempt, attempt_id)
        if run is not None and attempt is not None and run.status == "queued":
            execute_run(db, run, attempt)
    finally:
        db.close()


def _queue_or_execute(run: models.TestRun, attempt: models.TestAttempt, background: BackgroundTasks, db: Session) -> None:
    if get_settings().execution_mode == "celery":
        try:
            execute_run_task.delay(run.id)
        except Exception as exc:
            run.status = transition(run.status, "infra_error")
            attempt.status = "infra_error"
            attempt.error_code = "queue_unavailable"
            attempt.finished_at = now()
            run.finished_at = now()
            db.commit()
            raise HTTPException(status_code=503, detail="task queue is unavailable") from exc
    else:
        background.add_task(_background_execute, run.id, attempt.id)


@app.post("/api/v1/projects/{project_id}/runs", response_model=RunOut, status_code=201)
def create_run(project_id: str, payload: RunCreate, background: BackgroundTasks, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> RunOut:
    actor, role = headers
    require_project(db, project_id, actor, role)
    if get_settings().execution_mode == "celery":
        assert_broker_available()
    existing = db.query(models.TestRun).filter(models.TestRun.project_id == project_id, models.TestRun.idempotency_key == payload.idempotency_key).first()
    if existing is not None:
        same_request = (
            existing.environment_id == payload.environment_id
            and existing.test_case_version_id == payload.test_case_version_id
            and existing.requested_by == payload.requested_by
            and existing.executor_kind == payload.executor_kind
            and existing.timeout_seconds == payload.timeout_seconds
        )
        if not same_request:
            raise HTTPException(status_code=409, detail="idempotency key is already bound to a different request")
        return serialize_run(db, existing)
    env = db.get(models.Environment, payload.environment_id)
    version = db.get(models.TestCaseVersion, payload.test_case_version_id)
    if env is None or env.project_id != project_id or not env.enabled:
        raise HTTPException(status_code=400, detail="environment is missing or disabled")
    case = db.get(models.TestCase, version.test_case_id) if version else None
    if version is None or case is None or case.project_id != project_id:
        raise HTTPException(status_code=400, detail="test case version is invalid")
    run = models.TestRun(project_id=project_id, environment_id=env.id, test_case_version_id=version.id, status="created", idempotency_key=payload.idempotency_key, requested_by=payload.requested_by, executor_kind=payload.executor_kind, timeout_seconds=payload.timeout_seconds)
    db.add(run)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.query(models.TestRun).filter(models.TestRun.project_id == project_id, models.TestRun.idempotency_key == payload.idempotency_key).first()
        if existing is None:
            raise
        same_request = (
            existing.environment_id == payload.environment_id
            and existing.test_case_version_id == payload.test_case_version_id
            and existing.requested_by == payload.requested_by
            and existing.executor_kind == payload.executor_kind
            and existing.timeout_seconds == payload.timeout_seconds
        )
        if not same_request:
            raise HTTPException(status_code=409, detail="idempotency key is already bound to a different request")
        return serialize_run(db, existing)
    attempt = models.TestAttempt(run_id=run.id, attempt_number=1, status="queued")
    db.add(attempt)
    run.status = "queued"
    record(db, actor=actor, action="run.created", resource_type="run", resource_id=run.id, project_id=project_id, metadata={"idempotency_key": payload.idempotency_key})
    db.commit()
    db.refresh(run)
    _queue_or_execute(run, attempt, background, db)
    return serialize_run(db, run)


@app.get("/api/v1/runs/{run_id}", response_model=RunOut)
def get_run(run_id: str, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> RunOut:
    actor, role = headers
    run = db.get(models.TestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    require_project(db, run.project_id, actor, role)
    return serialize_run(db, run)


@app.post("/api/v1/runs/{run_id}/cancel", response_model=RunOut)
def cancel_run(run_id: str, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> RunOut:
    actor, role = headers
    run = db.get(models.TestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    require_project(db, run.project_id, actor, role)
    if run.status in {"created", "queued", "leased", "running"}:
        run.status = "cancelled"
        run.finished_at = now()
        attempt = db.query(models.TestAttempt).filter(models.TestAttempt.run_id == run.id).order_by(models.TestAttempt.attempt_number.desc()).first()
        if attempt:
            attempt.status = "cancelled"
            attempt.finished_at = now()
        record(db, actor=actor, action="run.cancelled", resource_type="run", resource_id=run.id, project_id=run.project_id)
        db.commit()
    return serialize_run(db, run)


@app.post("/api/v1/runs/{run_id}/retry", response_model=RunOut)
def retry_run(run_id: str, background: BackgroundTasks, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> RunOut:
    actor, role = headers
    run = db.get(models.TestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    require_project(db, run.project_id, actor, role)
    if get_settings().execution_mode == "celery":
        assert_broker_available()
    if run.status not in {"failed", "timeout", "infra_error", "cancelled", "evidence_incomplete"}:
        raise HTTPException(status_code=409, detail="run is not retryable")
    latest = db.query(models.TestAttempt).filter(models.TestAttempt.run_id == run.id).order_by(models.TestAttempt.attempt_number.desc()).first()
    attempt = models.TestAttempt(run_id=run.id, attempt_number=(latest.attempt_number + 1 if latest else 1), status="queued")
    db.add(attempt)
    run.status = "queued"
    run.finished_at = None
    record(db, actor=actor, action="run.retried", resource_type="run", resource_id=run.id, project_id=run.project_id)
    db.commit()
    db.refresh(run)
    _queue_or_execute(run, attempt, background, db)
    return serialize_run(db, run)


@app.get("/api/v1/runs/{run_id}/artifacts", response_model=list[ArtifactOut])
def list_artifacts(run_id: str, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> list[ArtifactOut]:
    actor, role = headers
    run = db.get(models.TestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    require_project(db, run.project_id, actor, role)
    attempts = db.query(models.TestAttempt).filter(models.TestAttempt.run_id == run.id).all()
    artifacts = [a for attempt in attempts for a in db.query(models.Artifact).filter(models.Artifact.attempt_id == attempt.id).all()]
    if any(not store.verify(a.object_key, a.sha256, a.byte_size) for a in artifacts):
        raise HTTPException(status_code=409, detail="artifact integrity check failed")
    return [ArtifactOut(id=a.id, kind=a.kind, object_key=a.object_key, sha256=a.sha256, byte_size=a.byte_size, content_type=a.content_type, created_at=a.created_at) for a in artifacts]


@app.get("/api/v1/artifacts/{artifact_id}/download")
def download_artifact(artifact_id: str, db: Session = Depends(get_db), headers: tuple[str, str] = Depends(actor_from_headers)) -> Response:
    actor, role = headers
    artifact = db.get(models.Artifact, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="artifact not found")
    attempt = db.get(models.TestAttempt, artifact.attempt_id)
    run = db.get(models.TestRun, attempt.run_id) if attempt is not None else None
    if run is None:
        raise HTTPException(status_code=404, detail="artifact not found")
    require_project(db, run.project_id, actor, role)
    try:
        content = store.get(artifact.object_key)
    except ArtifactNotFound as exc:
        raise HTTPException(status_code=404, detail="artifact object not found") from exc
    except ArtifactStoreError as exc:
        raise HTTPException(status_code=503, detail="artifact storage is unavailable") from exc
    if len(content) != artifact.byte_size or sha256(content).hexdigest() != artifact.sha256:
        raise HTTPException(status_code=409, detail="artifact integrity check failed")
    filename = artifact.kind.replace('"', "_").replace("\r", "_").replace("\n", "_")
    return Response(content=content, media_type=artifact.content_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.post("/api/v1/ci/projects/{project_id}/runs", response_model=RunOut, status_code=201)
def ci_run(project_id: str, payload: RunCreate, background: BackgroundTasks, db: Session = Depends(get_db), x_actor: str | None = Header(default="ci")) -> RunOut:
    return create_run(project_id, payload, background, db, (x_actor or "ci", "project_admin"))


@app.post("/api/v1/workers/register")
def register_worker_endpoint(payload: WorkerRegister, db: Session = Depends(get_db)) -> dict[str, object]:
    worker = register_worker(db, payload.worker_id, payload.protocol_version, payload.capabilities)
    return {"worker_id": worker.worker_id, "status": worker.status, "protocol_version": worker.protocol_version}


@app.post("/api/v1/workers/heartbeat")
def heartbeat(payload: WorkerHeartbeat, db: Session = Depends(get_db)) -> dict[str, str]:
    worker = db.query(models.WorkerRecord).filter(models.WorkerRecord.worker_id == payload.worker_id).first()
    if worker is None:
        raise HTTPException(status_code=404, detail="worker not registered")
    worker.status = payload.status
    worker.last_heartbeat = now()
    db.commit()
    return {"worker_id": worker.worker_id, "status": worker.status}
