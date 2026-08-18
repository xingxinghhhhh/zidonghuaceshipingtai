import json
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from hashlib import sha256
from typing import cast

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models
from .audit import record
from .auth import (
    PROJECT_ADMIN,
    CIIdentity,
    Identity,
    actor_from_headers,
    ci_token,
    clear_login_failures,
    create_session,
    current_identity,
    hash_password,
    login_allowed,
    record_login_failure,
    require_audit_read,
    require_case_write,
    require_ci_scope,
    require_member_read,
    require_platform_admin,
    require_project_admin,
    service_token,
    verify_password,
)
from .config import get_settings
from .db import assert_database_ready, get_db, init_db
from .execution import execute_run, register_worker
from .schemas import (
    ArtifactOut,
    AttemptOut,
    AuditOut,
    CIRunCreate,
    CITokenCreate,
    CITokenCreated,
    CITokenOut,
    EnvironmentCreate,
    EnvironmentOut,
    LoginRequest,
    MemberCreate,
    MemberOut,
    PlatformUserCreate,
    ProjectCreate,
    ProjectOut,
    QualityGateOut,
    RunCreate,
    RunOut,
    TestCaseCreate,
    TestCaseOut,
    TestCaseVersionCreate,
    TestCaseVersionOut,
    UserOut,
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
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["content-type", "x-csrf-token"],
)


@app.middleware("http")
async def same_origin_for_state_changes(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if origin and origin != get_settings().web_origin:
            return Response(status_code=403, content='{"detail":"invalid request origin"}', media_type="application/json")
    return await call_next(request)


@app.on_event("startup")
def startup() -> None:
    init_db()


def now() -> datetime:
    return datetime.now(timezone.utc)


def serialize_user(user: models.User) -> UserOut:
    return UserOut(id=user.id, username=user.username, platform_role=user.platform_role, active=user.active, created_at=user.created_at)


def serialize_project(project: models.Project) -> ProjectOut:
    return ProjectOut(id=project.id, name=project.name, owner_actor=project.owner_actor, owner_user_id=project.owner_user_id, created_at=project.created_at)


def serialize_env(env: models.Environment) -> EnvironmentOut:
    return EnvironmentOut(id=env.id, project_id=env.project_id, name=env.name, base_url=env.base_url, variables=json.loads(env.variables_json), enabled=env.enabled, created_at=env.created_at)


def serialize_version(version: models.TestCaseVersion) -> TestCaseVersionOut:
    return TestCaseVersionOut(id=version.id, test_case_id=version.test_case_id, version=version.version, schema_version=version.schema_version, payload=json.loads(version.payload_json), created_at=version.created_at)


def serialize_run(db: Session, run: models.TestRun) -> RunOut:
    attempts = db.query(models.TestAttempt).filter(models.TestAttempt.run_id == run.id).order_by(models.TestAttempt.attempt_number).all()
    artifacts = [artifact for attempt in attempts for artifact in db.query(models.Artifact).filter(models.Artifact.attempt_id == attempt.id).all()]
    return RunOut(id=run.id, project_id=run.project_id, environment_id=run.environment_id, test_case_version_id=run.test_case_version_id, status=run.status, idempotency_key=run.idempotency_key, requested_by=run.requested_by, executor_kind=run.executor_kind, timeout_seconds=run.timeout_seconds, source=run.source, ref=run.ref, commit=run.commit, created_at=run.created_at, updated_at=run.updated_at, finished_at=run.finished_at, attempts=[AttemptOut(id=a.id, attempt_number=a.attempt_number, status=a.status, worker_id=a.worker_id, lease_id=a.lease_id, leased_at=a.leased_at, heartbeat_at=a.heartbeat_at, error_code=a.error_code, started_at=a.started_at, finished_at=a.finished_at) for a in attempts], artifacts=[ArtifactOut(id=a.id, kind=a.kind, object_key=a.object_key, sha256=a.sha256, byte_size=a.byte_size, content_type=a.content_type, created_at=a.created_at) for a in artifacts])


def serialize_ci_token(token: models.CIServiceToken, *, plaintext: str | None = None) -> CITokenOut | CITokenCreated:
    common = {"id": token.id, "project_id": token.project_id, "name": token.name, "scopes": json.loads(token.scopes_json), "expires_at": token.expires_at, "revoked_at": token.revoked_at, "created_by_user_id": token.created_by_user_id, "created_at": token.created_at, "last_used_at": token.last_used_at}
    if plaintext is None:
        return CITokenOut(**common)
    return CITokenCreated(**common, token=plaintext)


def quality_gate(db: Session, run: models.TestRun) -> QualityGateOut:
    latest = db.query(models.TestAttempt).filter(models.TestAttempt.run_id == run.id).order_by(models.TestAttempt.attempt_number.desc()).first()
    error_code = latest.error_code if latest is not None else None
    if run.status in {"created", "queued", "leased", "running", "finalizing"}:
        return QualityGateOut(run_id=run.id, run_status=run.status, status="pending", reason="run_in_progress")
    if run.status == "passed":
        return QualityGateOut(run_id=run.id, run_status=run.status, status="passed", reason="passed")
    reasons = {"failed": "assertion_failed", "timeout": "timeout", "infra_error": "infra_error", "evidence_incomplete": "evidence_incomplete", "cancelled": "cancelled"}
    return QualityGateOut(run_id=run.id, run_status=run.status, status="failed", reason=reasons.get(run.status, error_code or "run_failed"))


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/v1/auth/login", response_model=UserOut)
def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)) -> UserOut:
    if not login_allowed(payload.username):
        raise HTTPException(status_code=429, detail="too many login attempts")
    user = db.query(models.User).filter(models.User.username == payload.username).first()
    if user is None or not user.active or not verify_password(user.password_hash, payload.password):
        record_login_failure(payload.username)
        raise HTTPException(status_code=401, detail="invalid username or password")
    clear_login_failures(payload.username)
    _session, raw_token, raw_csrf = create_session(db, user)
    db.commit()
    settings = get_settings()
    response.set_cookie(settings.session_cookie_name, raw_token, max_age=settings.session_ttl_seconds, httponly=True, secure=settings.cookie_secure, samesite="lax", path="/")
    response.set_cookie(settings.csrf_cookie_name, raw_csrf, max_age=settings.session_ttl_seconds, httponly=False, secure=settings.cookie_secure, samesite="lax", path="/")
    return serialize_user(user)


@app.get("/api/v1/auth/me", response_model=UserOut)
def me(identity: Identity = Depends(current_identity), db: Session = Depends(get_db)) -> UserOut:
    user = db.get(models.User, identity.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="authentication required")
    return serialize_user(user)


@app.post("/api/v1/auth/logout")
def logout(response: Response, identity: Identity = Depends(current_identity), db: Session = Depends(get_db)) -> dict[str, str]:
    session = db.get(models.UserSession, identity.session_id)
    if session is not None:
        session.revoked_at = now()
        db.commit()
    settings = get_settings()
    response.delete_cookie(settings.session_cookie_name, path="/")
    response.delete_cookie(settings.csrf_cookie_name, path="/")
    return {"status": "logged_out"}


@app.post("/api/v1/platform/users", response_model=UserOut, status_code=201)
def create_platform_user(payload: PlatformUserCreate, db: Session = Depends(get_db), identity: Identity = Depends(require_platform_admin)) -> UserOut:
    del identity
    if len(payload.password) < get_settings().password_min_length:
        raise HTTPException(status_code=422, detail="password does not meet minimum length")
    if db.query(models.User).filter(models.User.username == payload.username).first() is not None:
        raise HTTPException(status_code=409, detail="username already exists")
    user = models.User(username=payload.username, password_hash=hash_password(payload.password), platform_role=payload.platform_role, active=True)
    db.add(user)
    db.commit()
    db.refresh(user)
    return serialize_user(user)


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
def create_project(payload: ProjectCreate, db: Session = Depends(get_db), identity: Identity = Depends(require_platform_admin)) -> ProjectOut:
    project = models.Project(name=payload.name, owner_actor=identity.username, owner_user_id=identity.user_id)
    db.add(project)
    db.flush()
    db.add(models.ProjectMember(project_id=project.id, user_id=identity.user_id, role=PROJECT_ADMIN))
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="project.created", resource_type="project", resource_id=project.id, project_id=project.id)
    db.commit()
    db.refresh(project)
    return serialize_project(project)


@app.get("/api/v1/projects/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> ProjectOut:
    project = require_member_read(db, project_id, identity)
    return serialize_project(project)


@app.post("/api/v1/projects/{project_id}/members", response_model=MemberOut)
def upsert_member(project_id: str, payload: MemberCreate, db: Session = Depends(get_db), identity: Identity = Depends(require_platform_admin)) -> MemberOut:
    project = require_project_admin(db, project_id, identity)
    user = db.query(models.User).filter(models.User.username == payload.username).first()
    if user is None or not user.active:
        raise HTTPException(status_code=404, detail="user not found")
    member = db.query(models.ProjectMember).filter(models.ProjectMember.project_id == project.id, models.ProjectMember.user_id == user.id).first()
    if member is None:
        member = models.ProjectMember(project_id=project.id, user_id=user.id, role=payload.role)
        db.add(member)
    else:
        member.role = payload.role
    db.commit()
    return MemberOut(project_id=project.id, user_id=user.id, username=user.username, role=payload.role)


@app.get("/api/v1/projects/{project_id}/audit", response_model=list[AuditOut])
def list_audit(project_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> list[AuditOut]:
    require_audit_read(db, project_id, identity)
    events = db.query(models.AuditEvent).filter(models.AuditEvent.project_id == project_id).order_by(models.AuditEvent.created_at).all()
    return [
        AuditOut(
            id=event.id,
            actor=event.actor,
            actor_user_id=event.actor_user_id,
            action=event.action,
            resource_type=event.resource_type,
            resource_id=event.resource_id,
            metadata=json.loads(event.metadata_json),
            created_at=event.created_at,
        )
        for event in events
    ]


@app.post("/api/v1/projects/{project_id}/environments", response_model=EnvironmentOut, status_code=201)
def create_environment(project_id: str, payload: EnvironmentCreate, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> EnvironmentOut:
    require_project_admin(db, project_id, identity)
    env = models.Environment(project_id=project_id, name=payload.name, base_url=payload.base_url, variables_json=json.dumps(payload.variables), enabled=payload.enabled)
    db.add(env)
    db.flush()
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="environment.created", resource_type="environment", resource_id=env.id, project_id=project_id)
    db.commit()
    db.refresh(env)
    return serialize_env(env)


@app.post("/api/v1/projects/{project_id}/test-cases", response_model=TestCaseOut, status_code=201)
def create_test_case(project_id: str, payload: TestCaseCreate, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> TestCaseOut:
    require_case_write(db, project_id, identity)
    case = models.TestCase(project_id=project_id, name=payload.name)
    db.add(case)
    db.flush()
    version = models.TestCaseVersion(test_case_id=case.id, version=1, payload_json=payload.payload.model_dump_json())
    db.add(version)
    db.flush()
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="test_case.created", resource_type="test_case", resource_id=case.id, project_id=project_id)
    db.commit()
    db.refresh(case)
    db.refresh(version)
    return TestCaseOut(id=case.id, project_id=case.project_id, name=case.name, versions=[serialize_version(version)], created_at=case.created_at)


@app.post("/api/v1/test-cases/{test_case_id}/versions", response_model=TestCaseVersionOut, status_code=201)
def create_case_version(test_case_id: str, payload: TestCaseVersionCreate, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> TestCaseVersionOut:
    case = db.get(models.TestCase, test_case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="test case not found")
    require_case_write(db, case.project_id, identity)
    latest = db.query(models.TestCaseVersion).filter(models.TestCaseVersion.test_case_id == test_case_id).order_by(models.TestCaseVersion.version.desc()).first()
    version = models.TestCaseVersion(test_case_id=test_case_id, version=(latest.version + 1 if latest else 1), payload_json=payload.payload.model_dump_json())
    db.add(version)
    db.flush()
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="test_case_version.created", resource_type="test_case_version", resource_id=version.id, project_id=case.project_id)
    db.commit()
    db.refresh(version)
    return serialize_version(version)


@app.get("/api/v1/test-cases/{test_case_id}", response_model=TestCaseOut)
def get_test_case(test_case_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> TestCaseOut:
    case = db.get(models.TestCase, test_case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="test case not found")
    require_member_read(db, case.project_id, identity)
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
def create_run(project_id: str, payload: RunCreate, background: BackgroundTasks, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> RunOut:
    require_case_write(db, project_id, identity)
    return _create_run(
        project_id,
        payload,
        background,
        db,
        requested_by=identity.username,
        audit_actor=identity.username,
        audit_actor_user_id=identity.user_id,
    )


def _create_run(
    project_id: str,
    payload: RunCreate | CIRunCreate,
    background: BackgroundTasks,
    db: Session,
    *,
    requested_by: str,
    audit_actor: str,
    audit_actor_user_id: str | None,
) -> RunOut:
    if get_settings().execution_mode == "celery":
        assert_broker_available()
    existing = db.query(models.TestRun).filter(models.TestRun.project_id == project_id, models.TestRun.idempotency_key == payload.idempotency_key).first()
    if existing is not None:
        same_request = (
            existing.environment_id == payload.environment_id
            and existing.test_case_version_id == payload.test_case_version_id
            and existing.executor_kind == payload.executor_kind
            and existing.timeout_seconds == payload.timeout_seconds
            and existing.source == getattr(payload, "source", None)
            and existing.ref == getattr(payload, "ref", None)
            and existing.commit == getattr(payload, "commit", None)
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
    run = models.TestRun(project_id=project_id, environment_id=env.id, test_case_version_id=version.id, status="created", idempotency_key=payload.idempotency_key, requested_by=requested_by, executor_kind=payload.executor_kind, timeout_seconds=payload.timeout_seconds, source=getattr(payload, "source", None), ref=getattr(payload, "ref", None), commit=getattr(payload, "commit", None))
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
            and existing.executor_kind == payload.executor_kind
            and existing.timeout_seconds == payload.timeout_seconds
            and existing.source == getattr(payload, "source", None)
            and existing.ref == getattr(payload, "ref", None)
            and existing.commit == getattr(payload, "commit", None)
        )
        if not same_request:
            raise HTTPException(status_code=409, detail="idempotency key is already bound to a different request")
        return serialize_run(db, existing)
    attempt = models.TestAttempt(run_id=run.id, attempt_number=1, status="queued")
    db.add(attempt)
    run.status = "queued"
    record(db, actor=audit_actor, actor_user_id=audit_actor_user_id, action="run.created", resource_type="run", resource_id=run.id, project_id=project_id, metadata={"idempotency_key": payload.idempotency_key, "source": getattr(payload, "source", None), "ref": getattr(payload, "ref", None), "commit": getattr(payload, "commit", None)})
    db.commit()
    db.refresh(run)
    _queue_or_execute(run, attempt, background, db)
    return serialize_run(db, run)


@app.get("/api/v1/runs/{run_id}", response_model=RunOut)
def get_run(run_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> RunOut:
    run = db.get(models.TestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    require_member_read(db, run.project_id, identity)
    return serialize_run(db, run)


@app.post("/api/v1/runs/{run_id}/cancel", response_model=RunOut)
def cancel_run(run_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> RunOut:
    run = db.get(models.TestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    require_case_write(db, run.project_id, identity)
    if run.status in {"created", "queued", "leased", "running"}:
        run.status = "cancelled"
        run.finished_at = now()
        attempt = db.query(models.TestAttempt).filter(models.TestAttempt.run_id == run.id).order_by(models.TestAttempt.attempt_number.desc()).first()
        if attempt:
            attempt.status = "cancelled"
            attempt.finished_at = now()
        record(db, actor=identity.username, actor_user_id=identity.user_id, action="run.cancelled", resource_type="run", resource_id=run.id, project_id=run.project_id)
        db.commit()
    return serialize_run(db, run)


@app.post("/api/v1/runs/{run_id}/retry", response_model=RunOut)
def retry_run(run_id: str, background: BackgroundTasks, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> RunOut:
    run = db.get(models.TestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    require_case_write(db, run.project_id, identity)
    if get_settings().execution_mode == "celery":
        assert_broker_available()
    if run.status not in {"failed", "timeout", "infra_error", "cancelled", "evidence_incomplete"}:
        raise HTTPException(status_code=409, detail="run is not retryable")
    latest = db.query(models.TestAttempt).filter(models.TestAttempt.run_id == run.id).order_by(models.TestAttempt.attempt_number.desc()).first()
    attempt = models.TestAttempt(run_id=run.id, attempt_number=(latest.attempt_number + 1 if latest else 1), status="queued")
    db.add(attempt)
    run.status = "queued"
    run.finished_at = None
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="run.retried", resource_type="run", resource_id=run.id, project_id=run.project_id)
    db.commit()
    db.refresh(run)
    _queue_or_execute(run, attempt, background, db)
    return serialize_run(db, run)


@app.get("/api/v1/runs/{run_id}/artifacts", response_model=list[ArtifactOut])
def list_artifacts(run_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> list[ArtifactOut]:
    run = db.get(models.TestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    require_member_read(db, run.project_id, identity)
    attempts = db.query(models.TestAttempt).filter(models.TestAttempt.run_id == run.id).all()
    artifacts = [a for attempt in attempts for a in db.query(models.Artifact).filter(models.Artifact.attempt_id == attempt.id).all()]
    if any(not store.verify(a.object_key, a.sha256, a.byte_size) for a in artifacts):
        raise HTTPException(status_code=409, detail="artifact integrity check failed")
    return [ArtifactOut(id=a.id, kind=a.kind, object_key=a.object_key, sha256=a.sha256, byte_size=a.byte_size, content_type=a.content_type, created_at=a.created_at) for a in artifacts]


@app.get("/api/v1/artifacts/{artifact_id}/download")
def download_artifact(artifact_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> Response:
    artifact = db.get(models.Artifact, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="artifact not found")
    attempt = db.get(models.TestAttempt, artifact.attempt_id)
    run = db.get(models.TestRun, attempt.run_id) if attempt is not None else None
    if run is None:
        raise HTTPException(status_code=404, detail="artifact not found")
    require_member_read(db, run.project_id, identity)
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


@app.post("/api/v1/projects/{project_id}/ci-tokens", response_model=CITokenCreated, status_code=201)
def create_ci_token(project_id: str, payload: CITokenCreate, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> CITokenCreated:
    require_project_admin(db, project_id, identity)
    expires_at = payload.expires_at.replace(tzinfo=timezone.utc) if payload.expires_at is not None and payload.expires_at.tzinfo is None else payload.expires_at
    if expires_at is not None and expires_at <= now():
        raise HTTPException(status_code=422, detail="expires_at must be in the future")
    plaintext = f"tst_ci_{secrets.token_urlsafe(32)}"
    token = models.CIServiceToken(project_id=project_id, name=payload.name, token_hash=sha256(plaintext.encode("utf-8")).hexdigest(), scopes_json=json.dumps(payload.scopes), expires_at=expires_at, created_by_user_id=identity.user_id)
    db.add(token)
    db.flush()
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="ci_token.created", resource_type="ci_token", resource_id=token.id, project_id=project_id, metadata={"name": token.name, "scopes": payload.scopes, "expires_at": expires_at.isoformat() if expires_at else None})
    db.commit()
    db.refresh(token)
    return cast(CITokenCreated, serialize_ci_token(token, plaintext=plaintext))


@app.get("/api/v1/projects/{project_id}/ci-tokens", response_model=list[CITokenOut])
def list_ci_tokens(project_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> list[CITokenOut]:
    require_project_admin(db, project_id, identity)
    tokens = db.query(models.CIServiceToken).filter(models.CIServiceToken.project_id == project_id).order_by(models.CIServiceToken.created_at).all()
    return [serialize_ci_token(token) for token in tokens]


@app.post("/api/v1/projects/{project_id}/ci-tokens/{token_id}/revoke", response_model=CITokenOut)
def revoke_ci_token(project_id: str, token_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> CITokenOut:
    require_project_admin(db, project_id, identity)
    token = db.get(models.CIServiceToken, token_id)
    if token is None or token.project_id != project_id:
        raise HTTPException(status_code=404, detail="CI token not found")
    if token.revoked_at is None:
        token.revoked_at = now()
        record(db, actor=identity.username, actor_user_id=identity.user_id, action="ci_token.revoked", resource_type="ci_token", resource_id=token.id, project_id=project_id, metadata={"name": token.name})
        db.commit()
        db.refresh(token)
    return serialize_ci_token(token)


@app.post("/api/v1/ci/projects/{project_id}/runs", response_model=RunOut, status_code=201)
def ci_run(project_id: str, payload: CIRunCreate, background: BackgroundTasks, db: Session = Depends(get_db), token: CIIdentity = Depends(ci_token)) -> RunOut:
    require_ci_scope(token, "run:submit")
    run = _create_run(project_id, payload, background, db, requested_by=f"ci:{token.token_id}", audit_actor=f"ci:{token.token_id}", audit_actor_user_id=None)
    record(db, actor=f"ci:{token.token_id}", action="ci_run.submitted", resource_type="run", resource_id=run.id, project_id=project_id, metadata={"idempotency_key": payload.idempotency_key})
    db.commit()
    return run


def _ci_run_for_token(run_id: str, db: Session, token: CIIdentity) -> models.TestRun:
    run = db.get(models.TestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.project_id != token.project_id:
        raise HTTPException(status_code=403, detail="permission denied")
    return run


@app.get("/api/v1/ci/runs/{run_id}", response_model=RunOut)
def ci_get_run(run_id: str, db: Session = Depends(get_db), token: CIIdentity = Depends(ci_token)) -> RunOut:
    require_ci_scope(token, "run:read")
    run = _ci_run_for_token(run_id, db, token)
    record(db, actor=f"ci:{token.token_id}", action="ci_run.read", resource_type="run", resource_id=run.id, project_id=run.project_id)
    db.commit()
    return serialize_run(db, run)


@app.get("/api/v1/ci/runs/{run_id}/quality-gate", response_model=QualityGateOut)
def ci_quality_gate(run_id: str, db: Session = Depends(get_db), token: CIIdentity = Depends(ci_token)) -> QualityGateOut:
    require_ci_scope(token, "run:read")
    run = _ci_run_for_token(run_id, db, token)
    gate = quality_gate(db, run)
    record(db, actor=f"ci:{token.token_id}", action="ci_quality_gate.read", resource_type="run", resource_id=run.id, project_id=run.project_id, metadata={"status": gate.status, "reason": gate.reason})
    db.commit()
    return gate


@app.post("/api/v1/workers/register")
def register_worker_endpoint(payload: WorkerRegister, db: Session = Depends(get_db), _: None = Depends(service_token)) -> dict[str, object]:
    worker = register_worker(db, payload.worker_id, payload.protocol_version, payload.capabilities)
    return {"worker_id": worker.worker_id, "status": worker.status, "protocol_version": worker.protocol_version}


@app.post("/api/v1/workers/heartbeat")
def heartbeat(payload: WorkerHeartbeat, db: Session = Depends(get_db), _: None = Depends(service_token)) -> dict[str, str]:
    worker = db.query(models.WorkerRecord).filter(models.WorkerRecord.worker_id == payload.worker_id).first()
    if worker is None:
        raise HTTPException(status_code=404, detail="worker not registered")
    worker.status = payload.status
    worker.last_heartbeat = now()
    db.commit()
    return {"worker_id": worker.worker_id, "status": worker.status}
