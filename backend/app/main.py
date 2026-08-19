import json
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from hashlib import sha256
from typing import cast

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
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
    get_project_role,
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
from .crypto import SecretKeyUnavailable, assert_key_configured, encrypt_secret
from .db import assert_database_ready, get_db, init_db
from .diagnostics import project_failures, project_summary, run_diagnostics
from .execution import execute_run, register_worker
from .observability import (
    REQUEST_ID_HEADER,
    configure_structured_logging,
    log_event,
    new_request_id,
    observe_api,
    observe_run,
    record_auth,
    record_ci_gate,
    render_metrics,
    reset_request_context,
    set_request_context,
)
from .oidc import OIDCError, complete_login, local_login_allowed, start_login
from .plans import (
    CHILD_TERMINAL_STATES,
    plan_content_hash,
    plan_quality_gate,
    run_plan_inline,
    serialize_plan,
    serialize_plan_run,
    serialize_plan_version,
)
from .release import assert_release_settings
from .schemas import (
    ArtifactOut,
    AttemptOut,
    AuditOut,
    CIPlanRunCreate,
    CIRunCreate,
    CITokenCreate,
    CITokenCreated,
    CITokenOut,
    DiagnosticFailureOut,
    DiagnosticsSummaryOut,
    EnvironmentCreate,
    EnvironmentOut,
    EnvironmentSecretOut,
    EnvironmentSecretPut,
    EnvironmentVariableOut,
    EnvironmentVariablePut,
    LoginRequest,
    MemberCreate,
    MemberOut,
    PlanItemCreate,
    PlanItemOut,
    PlanQualityGateOut,
    PlanRunCreate,
    PlanRunOut,
    PlatformUserCreate,
    ProjectCreate,
    ProjectOut,
    QualityGateOut,
    RunCreate,
    RunDiagnosticsOut,
    RunOut,
    TestCaseCreate,
    TestCaseOut,
    TestCaseVersionCreate,
    TestCaseVersionOut,
    TestPlanCreate,
    TestPlanOut,
    TestPlanVersionCreate,
    TestPlanVersionOut,
    UserOut,
    WorkerHeartbeat,
    WorkerRegister,
)
from .state_machine import transition
from .storage import ArtifactNotFound, ArtifactStoreError, store
from .tasks import advance_plan_task, assert_broker_available, execute_run_task
from .variables import (
    plain_variables,
    secret_metadata,
    validate_secret_name,
    validate_variable_name,
)

app = FastAPI(title="Enterprise TestOps Platform", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[get_settings().web_origin],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["content-type", "x-csrf-token", "x-request-id"],
)


@app.middleware("http")
async def same_origin_for_state_changes(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if origin and origin != get_settings().web_origin:
            return Response(status_code=403, content='{"detail":"invalid request origin"}', media_type="application/json")
    return await call_next(request)


@app.middleware("http")
async def request_observability(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    request_id = new_request_id(request.headers.get(REQUEST_ID_HEADER))
    token = set_request_context(request_id=request_id)
    started = __import__("time").monotonic()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers[REQUEST_ID_HEADER] = request_id
        return response
    finally:
        route = request.scope.get("route")
        route_name = getattr(route, "path", None) or ("/unknown" if request.url.path.startswith("/api/") else request.url.path)
        duration = __import__("time").monotonic() - started
        if request.url.path != "/metrics":
            observe_api(request.method, str(route_name), status, duration)
            log_event("api_request", method=request.method, route=str(route_name), status=status, duration_ms=round(duration * 1000, 2))
        reset_request_context(token)


@app.on_event("startup")
def startup() -> None:
    if get_settings().app_env.strip().lower() in {"service", "release"}:
        assert_release_settings()
    configure_structured_logging()
    init_db()


def now() -> datetime:
    return datetime.now(timezone.utc)


def serialize_user(user: models.User) -> UserOut:
    return UserOut(id=user.id, username=user.username, platform_role=user.platform_role, active=user.active, created_at=user.created_at)


def _set_session_cookies(response: Response, raw_token: str, raw_csrf: str) -> None:
    settings = get_settings()
    response.set_cookie(settings.session_cookie_name, raw_token, max_age=settings.session_ttl_seconds, httponly=True, secure=settings.cookie_secure, samesite="lax", path="/")
    response.set_cookie(settings.csrf_cookie_name, raw_csrf, max_age=settings.session_ttl_seconds, httponly=False, secure=settings.cookie_secure, samesite="lax", path="/")


def serialize_project(project: models.Project) -> ProjectOut:
    return ProjectOut(id=project.id, name=project.name, owner_actor=project.owner_actor, owner_user_id=project.owner_user_id, created_at=project.created_at)


def serialize_env(db: Session, env: models.Environment) -> EnvironmentOut:
    return EnvironmentOut(id=env.id, project_id=env.project_id, name=env.name, base_url=env.base_url, variables=plain_variables(db, env), enabled=env.enabled, created_at=env.created_at)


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


def _plan_version_project(db: Session, version_id: str) -> tuple[models.TestPlanVersion, models.TestPlan]:
    version = db.get(models.TestPlanVersion, version_id)
    plan = db.get(models.TestPlan, version.test_plan_id) if version is not None else None
    if version is None or plan is None:
        raise HTTPException(status_code=404, detail="test plan version not found")
    return version, plan


def _plan_request_matches(plan_run: models.PlanRun, payload: PlanRunCreate | CIPlanRunCreate) -> bool:
    return (
        plan_run.environment_id == payload.environment_id
        and plan_run.plan_version_id == payload.plan_version_id
        and plan_run.executor_kind == "api"
        and plan_run.source == getattr(payload, "source", None)
        and plan_run.ref == getattr(payload, "ref", None)
        and plan_run.commit == getattr(payload, "commit", None)
    )


def _create_plan_run(
    project_id: str,
    payload: PlanRunCreate | CIPlanRunCreate,
    background: BackgroundTasks,
    db: Session,
    *,
    requested_by: str,
    requested_by_user_id: str | None,
    audit_actor: str,
    audit_actor_user_id: str | None,
) -> PlanRunOut:
    if get_settings().execution_mode == "celery":
        assert_broker_available()
    version, plan = _plan_version_project(db, payload.plan_version_id)
    if plan.project_id != project_id:
        raise HTTPException(status_code=403, detail="permission denied")
    if version.status != "published":
        raise HTTPException(status_code=409, detail="plan version is unpublished")
    env = db.get(models.Environment, payload.environment_id)
    if env is not None and env.project_id != project_id:
        raise HTTPException(status_code=403, detail="permission denied")
    if env is None or not env.enabled:
        raise HTTPException(status_code=400, detail="environment is missing or disabled")
    existing = db.query(models.PlanRun).filter(models.PlanRun.project_id == project_id, models.PlanRun.idempotency_key == payload.idempotency_key).first()
    if existing is not None:
        if not _plan_request_matches(existing, payload):
            raise HTTPException(status_code=409, detail="idempotency key is already bound to a different plan request")
        return serialize_plan_run(db, existing, serialize_run)
    plan_run = models.PlanRun(
        project_id=project_id,
        plan_version_id=version.id,
        environment_id=env.id,
        status="queued",
        idempotency_key=payload.idempotency_key,
        requested_by=requested_by,
        requested_by_user_id=requested_by_user_id,
        executor_kind="api",
        source=getattr(payload, "source", None),
        ref=getattr(payload, "ref", None),
        commit=getattr(payload, "commit", None),
    )
    db.add(plan_run)
    db.flush()
    items = db.query(models.PlanItem).filter(models.PlanItem.plan_version_id == version.id).order_by(models.PlanItem.ordinal).all()
    for item in items:
        db.add(models.PlanRunItem(plan_run_id=plan_run.id, plan_item_id=item.id, status="pending"))
    record(
        db,
        actor=audit_actor,
        actor_user_id=audit_actor_user_id,
        action="plan_run.created",
        resource_type="plan_run",
        resource_id=plan_run.id,
        project_id=project_id,
        metadata={"idempotency_key": payload.idempotency_key, "plan_version_id": version.id},
    )
    db.commit()
    db.refresh(plan_run)
    try:
        if get_settings().execution_mode == "celery":
            advance_plan_task.delay(plan_run.id)
        else:
            background.add_task(run_plan_inline, plan_run.id)
    except Exception as exc:
        plan_run.status = "failed"
        plan_run.finished_at = now()
        db.commit()
        raise HTTPException(status_code=503, detail="plan execution queue is unavailable") from exc
    return serialize_plan_run(db, plan_run, serialize_run)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
def metrics(db: Session = Depends(get_db)) -> Response:
    # Refreshing DB-backed gauges here keeps a standalone scrape useful even
    # when no execution request has recently touched the process.
    project_summary(db, "__all__")
    return Response(content=render_metrics(), media_type="text/plain; version=0.0.4")


@app.post("/api/v1/auth/login", response_model=UserOut)
def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)) -> UserOut:
    settings = get_settings()
    if not local_login_allowed(payload.username, settings):
        record_auth("local_auth_disabled")
        raise HTTPException(status_code=401, detail="local authentication is disabled")
    if not login_allowed(payload.username):
        record_auth("rate_limited")
        raise HTTPException(status_code=429, detail="too many login attempts")
    user = db.query(models.User).filter(models.User.username == payload.username).first()
    if user is None or not user.active or not verify_password(user.password_hash, payload.password):
        record_login_failure(payload.username)
        record_auth("failure")
        raise HTTPException(status_code=401, detail="invalid username or password")
    clear_login_failures(payload.username)
    _session, raw_token, raw_csrf = create_session(db, user)
    db.commit()
    _set_session_cookies(response, raw_token, raw_csrf)
    record(db, actor=user.username, actor_user_id=user.id, action="auth.login", resource_type="user", resource_id=user.id, metadata={"auth_source": "local_break_glass" if settings.auth_mode == "oidc" else "local", "result": "success"})
    db.commit()
    record_auth("success")
    return serialize_user(user)


@app.get("/api/v1/auth/oidc/start")
def oidc_start() -> RedirectResponse:
    try:
        return RedirectResponse(start_login(), status_code=307)
    except OIDCError as exc:
        raise HTTPException(status_code=503, detail="OIDC provider is unavailable") from exc


@app.get("/api/v1/auth/oidc/callback")
def oidc_callback(code: str | None = None, state: str | None = None, error: str | None = None, db: Session = Depends(get_db)) -> RedirectResponse:
    if error or not code or not state:
        raise HTTPException(status_code=401, detail="OIDC authentication failed")
    try:
        user, _session, raw_token, raw_csrf = complete_login(db, code, state)
    except OIDCError as exc:
        db.rollback()
        record_auth("oidc_failure")
        raise HTTPException(status_code=401, detail="OIDC authentication failed") from exc
    response = RedirectResponse(get_settings().web_origin, status_code=303)
    _set_session_cookies(response, raw_token, raw_csrf)
    record(db, actor=user.username, actor_user_id=user.id, action="auth.login", resource_type="user", resource_id=user.id, metadata={"auth_source": "oidc", "result": "success"})
    db.commit()
    record_auth("oidc_success")
    return response


@app.post("/api/v1/auth/oidc/logout")
def oidc_logout(response: Response, identity: Identity = Depends(current_identity), db: Session = Depends(get_db)) -> dict[str, str]:
    return logout(response, identity, db)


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
    try:
        assert_key_configured()
    except SecretKeyUnavailable as exc:
        raise HTTPException(status_code=503, detail="secret encryption is not configured") from exc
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
    try:
        for name in payload.variables:
            validate_variable_name(name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    env = models.Environment(project_id=project_id, name=payload.name, base_url=payload.base_url, variables_json=json.dumps(payload.variables), enabled=payload.enabled)
    db.add(env)
    db.flush()
    for name, value in payload.variables.items():
        db.add(models.EnvironmentVariable(environment_id=env.id, name=name, value=value, value_type="plain"))
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="environment.created", resource_type="environment", resource_id=env.id, project_id=project_id)
    db.commit()
    db.refresh(env)
    return serialize_env(db, env)


def _load_environment(environment_id: str, db: Session) -> models.Environment:
    environment = db.get(models.Environment, environment_id)
    if environment is None:
        raise HTTPException(status_code=404, detail="environment not found")
    return environment


@app.get("/api/v1/environments/{environment_id}", response_model=EnvironmentOut)
def get_environment(environment_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> EnvironmentOut:
    environment = _load_environment(environment_id, db)
    require_member_read(db, environment.project_id, identity)
    return serialize_env(db, environment)


@app.get("/api/v1/environments/{environment_id}/variables", response_model=list[EnvironmentVariableOut])
def list_environment_variables(environment_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> list[EnvironmentVariableOut]:
    environment = _load_environment(environment_id, db)
    require_member_read(db, environment.project_id, identity)
    values = plain_variables(db, environment)
    rows = db.query(models.EnvironmentVariable).filter(models.EnvironmentVariable.environment_id == environment.id).order_by(models.EnvironmentVariable.name).all()
    if rows:
        return [EnvironmentVariableOut(name=row.name, value=row.value, updated_at=row.updated_at) for row in rows if row.value_type == "plain" and row.name in values]
    return [EnvironmentVariableOut(name=name, value=value, updated_at=environment.created_at) for name, value in sorted(values.items())]


@app.put("/api/v1/environments/{environment_id}/variables/{name}", response_model=EnvironmentVariableOut)
def put_environment_variable(environment_id: str, name: str, payload: EnvironmentVariablePut, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> EnvironmentVariableOut:
    environment = _load_environment(environment_id, db)
    require_project_admin(db, environment.project_id, identity)
    try:
        validate_variable_name(name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    row = db.query(models.EnvironmentVariable).filter(models.EnvironmentVariable.environment_id == environment.id, models.EnvironmentVariable.name == name).first()
    if row is None:
        row = models.EnvironmentVariable(environment_id=environment.id, name=name, value=payload.value, value_type="plain")
        db.add(row)
    else:
        row.value = payload.value
    plain = plain_variables(db, environment)
    plain[name] = payload.value
    environment.variables_json = json.dumps(plain, ensure_ascii=False)
    db.flush()
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="environment_variable.upserted", resource_type="environment_variable", resource_id=row.id, project_id=environment.project_id, metadata={"name": name})
    db.commit()
    db.refresh(row)
    return EnvironmentVariableOut(name=row.name, value=row.value, updated_at=row.updated_at)


@app.delete("/api/v1/environments/{environment_id}/variables/{name}", status_code=204)
def delete_environment_variable(environment_id: str, name: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> Response:
    environment = _load_environment(environment_id, db)
    require_project_admin(db, environment.project_id, identity)
    row = db.query(models.EnvironmentVariable).filter(models.EnvironmentVariable.environment_id == environment.id, models.EnvironmentVariable.name == name).first()
    if row is None:
        raise HTTPException(status_code=404, detail="environment variable not found")
    db.delete(row)
    db.flush()
    remaining = {item.name: item.value for item in db.query(models.EnvironmentVariable).filter(models.EnvironmentVariable.environment_id == environment.id).order_by(models.EnvironmentVariable.name).all()}
    environment.variables_json = json.dumps(remaining, ensure_ascii=False)
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="environment_variable.deleted", resource_type="environment_variable", resource_id=row.id, project_id=environment.project_id, metadata={"name": name})
    db.commit()
    return Response(status_code=204)


@app.get("/api/v1/environments/{environment_id}/secrets", response_model=list[EnvironmentSecretOut])
def list_environment_secrets(environment_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> list[EnvironmentSecretOut]:
    environment = _load_environment(environment_id, db)
    require_case_write(db, environment.project_id, identity)
    return [EnvironmentSecretOut(name=row.name, updated_at=row.updated_at) for row in secret_metadata(db, environment.id)]


@app.put("/api/v1/environments/{environment_id}/secrets/{name}", response_model=EnvironmentSecretOut)
def put_environment_secret(environment_id: str, name: str, payload: EnvironmentSecretPut, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> EnvironmentSecretOut:
    environment = _load_environment(environment_id, db)
    require_project_admin(db, environment.project_id, identity)
    try:
        validate_secret_name(name)
        ciphertext, nonce, key_version = encrypt_secret(environment.id, name, payload.value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SecretKeyUnavailable as exc:
        raise HTTPException(status_code=503, detail="secret encryption is not configured") from exc
    row = db.query(models.EnvironmentSecret).filter(models.EnvironmentSecret.environment_id == environment.id, models.EnvironmentSecret.name == name).first()
    if row is None:
        row = models.EnvironmentSecret(environment_id=environment.id, name=name, ciphertext=ciphertext, nonce=nonce, key_version=key_version)
        db.add(row)
    else:
        row.ciphertext = ciphertext
        row.nonce = nonce
        row.key_version = key_version
    db.flush()
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="environment_secret.upserted", resource_type="environment_secret", resource_id=row.id, project_id=environment.project_id, metadata={"name": name, "key_version": key_version})
    db.commit()
    db.refresh(row)
    return EnvironmentSecretOut(name=row.name, updated_at=row.updated_at)


@app.delete("/api/v1/environments/{environment_id}/secrets/{name}", status_code=204)
def delete_environment_secret(environment_id: str, name: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> Response:
    environment = _load_environment(environment_id, db)
    require_project_admin(db, environment.project_id, identity)
    row = db.query(models.EnvironmentSecret).filter(models.EnvironmentSecret.environment_id == environment.id, models.EnvironmentSecret.name == name).first()
    if row is None:
        raise HTTPException(status_code=404, detail="environment secret not found")
    db.delete(row)
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="environment_secret.deleted", resource_type="environment_secret", resource_id=row.id, project_id=environment.project_id, metadata={"name": name})
    db.commit()
    return Response(status_code=204)


@app.post("/api/v1/projects/{project_id}/test-cases", response_model=TestCaseOut, status_code=201)
def create_test_case(project_id: str, payload: TestCaseCreate, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> TestCaseOut:
    require_case_write(db, project_id, identity)
    case = models.TestCase(project_id=project_id, name=payload.name)
    db.add(case)
    db.flush()
    version = models.TestCaseVersion(test_case_id=case.id, version=1, schema_version=payload.schema_version, payload_json=payload.payload.model_dump_json())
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
    version = models.TestCaseVersion(test_case_id=test_case_id, version=(latest.version + 1 if latest else 1), schema_version=payload.schema_version, payload_json=payload.payload.model_dump_json())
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


@app.post("/api/v1/projects/{project_id}/test-plans", response_model=TestPlanOut, status_code=201)
def create_test_plan(project_id: str, payload: TestPlanCreate, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> TestPlanOut:
    require_project_admin(db, project_id, identity)
    plan = models.TestPlan(project_id=project_id, name=payload.name)
    db.add(plan)
    db.flush()
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="test_plan.created", resource_type="test_plan", resource_id=plan.id, project_id=project_id)
    db.commit()
    db.refresh(plan)
    return serialize_plan(db, plan)


@app.get("/api/v1/test-plans/{plan_id}", response_model=TestPlanOut)
def get_test_plan(plan_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> TestPlanOut:
    plan = db.get(models.TestPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="test plan not found")
    require_member_read(db, plan.project_id, identity)
    return serialize_plan(db, plan)


@app.post("/api/v1/test-plans/{plan_id}/versions", response_model=TestPlanVersionOut, status_code=201)
def create_test_plan_version(plan_id: str, _payload: TestPlanVersionCreate, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> TestPlanVersionOut:
    plan = db.get(models.TestPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="test plan not found")
    require_project_admin(db, plan.project_id, identity)
    latest = db.query(models.TestPlanVersion).filter(models.TestPlanVersion.test_plan_id == plan.id).order_by(models.TestPlanVersion.version.desc()).first()
    version = models.TestPlanVersion(test_plan_id=plan.id, version=(latest.version + 1 if latest else 1), status="draft")
    db.add(version)
    db.flush()
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="test_plan_version.created", resource_type="test_plan_version", resource_id=version.id, project_id=plan.project_id)
    db.commit()
    db.refresh(version)
    return serialize_plan_version(db, version)


@app.get("/api/v1/test-plan-versions/{version_id}", response_model=TestPlanVersionOut)
def get_test_plan_version(version_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> TestPlanVersionOut:
    version, plan = _plan_version_project(db, version_id)
    require_member_read(db, plan.project_id, identity)
    return serialize_plan_version(db, version)


@app.post("/api/v1/test-plan-versions/{version_id}/items", response_model=PlanItemOut, status_code=201)
def add_test_plan_item(version_id: str, payload: PlanItemCreate, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> PlanItemOut:
    version, plan = _plan_version_project(db, version_id)
    require_project_admin(db, plan.project_id, identity)
    if version.status != "draft":
        raise HTTPException(status_code=409, detail="published plan versions are immutable")
    case_version = db.get(models.TestCaseVersion, payload.test_case_version_id)
    case = db.get(models.TestCase, case_version.test_case_id) if case_version else None
    if case_version is None or case is None or case.project_id != plan.project_id:
        raise HTTPException(status_code=403, detail="test case version belongs to another project")
    duplicate = db.query(models.PlanItem).filter(models.PlanItem.plan_version_id == version.id, models.PlanItem.ordinal == payload.ordinal).first()
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="plan ordinal is already occupied")
    item = models.PlanItem(plan_version_id=version.id, ordinal=payload.ordinal, test_case_version_id=case_version.id, enabled=payload.enabled)
    db.add(item)
    version.content_hash = None
    db.flush()
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="test_plan_item.created", resource_type="plan_item", resource_id=item.id, project_id=plan.project_id, metadata={"ordinal": item.ordinal})
    db.commit()
    db.refresh(item)
    return PlanItemOut(id=item.id, plan_version_id=item.plan_version_id, ordinal=item.ordinal, test_case_version_id=item.test_case_version_id, enabled=item.enabled, created_at=item.created_at)


@app.delete("/api/v1/test-plan-versions/{version_id}/items/{item_id}", status_code=204)
def delete_test_plan_item(version_id: str, item_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> Response:
    version, plan = _plan_version_project(db, version_id)
    require_project_admin(db, plan.project_id, identity)
    if version.status != "draft":
        raise HTTPException(status_code=409, detail="published plan versions are immutable")
    item = db.get(models.PlanItem, item_id)
    if item is None or item.plan_version_id != version.id:
        raise HTTPException(status_code=404, detail="plan item not found")
    db.delete(item)
    version.content_hash = None
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="test_plan_item.deleted", resource_type="plan_item", resource_id=item.id, project_id=plan.project_id)
    db.commit()
    return Response(status_code=204)


@app.post("/api/v1/test-plan-versions/{version_id}/publish", response_model=TestPlanVersionOut)
def publish_test_plan_version(version_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> TestPlanVersionOut:
    version, plan = _plan_version_project(db, version_id)
    require_project_admin(db, plan.project_id, identity)
    if version.status != "draft":
        raise HTTPException(status_code=409, detail="plan version is already published")
    items = db.query(models.PlanItem).filter(models.PlanItem.plan_version_id == version.id).all()
    if not items or not any(item.enabled for item in items):
        raise HTTPException(status_code=409, detail="empty plans cannot be published")
    version.status = "published"
    version.content_hash = plan_content_hash(db, version)
    version.published_at = now()
    record(db, actor=identity.username, actor_user_id=identity.user_id, action="test_plan_version.published", resource_type="test_plan_version", resource_id=version.id, project_id=plan.project_id, metadata={"content_hash": version.content_hash})
    db.commit()
    db.refresh(version)
    return serialize_plan_version(db, version)


@app.post("/api/v1/projects/{project_id}/plan-runs", response_model=PlanRunOut, status_code=201)
def create_plan_run(project_id: str, payload: PlanRunCreate, background: BackgroundTasks, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> PlanRunOut:
    require_case_write(db, project_id, identity)
    return _create_plan_run(project_id, payload, background, db, requested_by=identity.username, requested_by_user_id=identity.user_id, audit_actor=identity.username, audit_actor_user_id=identity.user_id)


@app.get("/api/v1/plan-runs/{plan_run_id}", response_model=PlanRunOut)
def get_plan_run(plan_run_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> PlanRunOut:
    plan_run = db.get(models.PlanRun, plan_run_id)
    if plan_run is None:
        raise HTTPException(status_code=404, detail="plan run not found")
    require_member_read(db, plan_run.project_id, identity)
    return serialize_plan_run(db, plan_run, serialize_run)


@app.get("/api/v1/plan-runs/{plan_run_id}/quality-gate", response_model=PlanQualityGateOut)
def get_plan_quality_gate(plan_run_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> PlanQualityGateOut:
    plan_run = db.get(models.PlanRun, plan_run_id)
    if plan_run is None:
        raise HTTPException(status_code=404, detail="plan run not found")
    require_member_read(db, plan_run.project_id, identity)
    return plan_quality_gate(db, plan_run)


@app.post("/api/v1/plan-runs/{plan_run_id}/cancel", response_model=PlanRunOut)
def cancel_plan_run(plan_run_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> PlanRunOut:
    plan_run = db.get(models.PlanRun, plan_run_id)
    if plan_run is None:
        raise HTTPException(status_code=404, detail="plan run not found")
    require_case_write(db, plan_run.project_id, identity)
    if plan_run.status in {"created", "queued", "running"}:
        plan_run.status = "cancelled"
        plan_run.finished_at = now()
        rows = db.query(models.PlanRunItem).filter(models.PlanRunItem.plan_run_id == plan_run.id).all()
        for row in rows:
            child = db.get(models.TestRun, row.test_run_id) if row.test_run_id else None
            if child is None:
                if row.status == "pending":
                    row.status = "cancelled"
                    row.finished_at = now()
                continue
            if child.status in {"created", "queued", "leased", "running"}:
                child.status = "cancelled"
                child.finished_at = now()
                attempt = db.query(models.TestAttempt).filter(models.TestAttempt.run_id == child.id).order_by(models.TestAttempt.attempt_number.desc()).first()
                if attempt is not None:
                    attempt.status = "cancelled"
                    attempt.finished_at = now()
            row.status = "cancelled" if child.status == "cancelled" else child.status
            row.finished_at = now() if row.status in CHILD_TERMINAL_STATES else None
        record(db, actor=identity.username, actor_user_id=identity.user_id, action="plan_run.cancelled", resource_type="plan_run", resource_id=plan_run.id, project_id=plan_run.project_id)
        db.commit()
    return serialize_plan_run(db, plan_run, serialize_run)


@app.post("/api/v1/ci/projects/{project_id}/plan-runs", response_model=PlanRunOut, status_code=201)
def ci_plan_run(project_id: str, payload: CIPlanRunCreate, background: BackgroundTasks, db: Session = Depends(get_db), token: CIIdentity = Depends(ci_token)) -> PlanRunOut:
    require_ci_scope(token, "run:submit")
    if token.project_id != project_id:
        raise HTTPException(status_code=403, detail="permission denied")
    return _create_plan_run(project_id, payload, background, db, requested_by=f"ci:{token.token_id}", requested_by_user_id=None, audit_actor=f"ci:{token.token_id}", audit_actor_user_id=None)


def _ci_plan_run_for_token(plan_run_id: str, db: Session, token: CIIdentity) -> models.PlanRun:
    plan_run = db.get(models.PlanRun, plan_run_id)
    if plan_run is None:
        raise HTTPException(status_code=404, detail="plan run not found")
    if plan_run.project_id != token.project_id:
        raise HTTPException(status_code=403, detail="permission denied")
    return plan_run


@app.get("/api/v1/ci/plan-runs/{plan_run_id}", response_model=PlanRunOut)
def ci_get_plan_run(plan_run_id: str, db: Session = Depends(get_db), token: CIIdentity = Depends(ci_token)) -> PlanRunOut:
    require_ci_scope(token, "run:read")
    plan_run = _ci_plan_run_for_token(plan_run_id, db, token)
    record(db, actor=f"ci:{token.token_id}", action="ci_plan_run.read", resource_type="plan_run", resource_id=plan_run.id, project_id=plan_run.project_id)
    db.commit()
    return serialize_plan_run(db, plan_run, serialize_run)


@app.get("/api/v1/ci/plan-runs/{plan_run_id}/quality-gate", response_model=PlanQualityGateOut)
def ci_get_plan_quality_gate(plan_run_id: str, db: Session = Depends(get_db), token: CIIdentity = Depends(ci_token)) -> PlanQualityGateOut:
    require_ci_scope(token, "run:read")
    plan_run = _ci_plan_run_for_token(plan_run_id, db, token)
    gate = plan_quality_gate(db, plan_run)
    record_ci_gate(gate.status)
    record(db, actor=f"ci:{token.token_id}", action="ci_plan_quality_gate.read", resource_type="plan_run", resource_id=plan_run.id, project_id=plan_run.project_id, metadata={"status": gate.status, "reason": gate.reason})
    db.commit()
    return gate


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


@app.get("/api/v1/projects/{project_id}/diagnostics/summary", response_model=DiagnosticsSummaryOut)
def get_diagnostics_summary(project_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> DiagnosticsSummaryOut:
    require_audit_read(db, project_id, identity)
    return DiagnosticsSummaryOut(**project_summary(db, project_id))


@app.get("/api/v1/projects/{project_id}/diagnostics/failures", response_model=list[DiagnosticFailureOut])
def get_diagnostics_failures(project_id: str, error_code: str | None = None, limit: int = 20, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> list[DiagnosticFailureOut]:
    require_audit_read(db, project_id, identity)
    return [DiagnosticFailureOut(**item) for item in project_failures(db, project_id, error_code, limit)]


@app.get("/api/v1/runs/{run_id}/diagnostics", response_model=RunDiagnosticsOut)
def get_run_diagnostics(run_id: str, db: Session = Depends(get_db), identity: Identity = Depends(actor_from_headers)) -> RunDiagnosticsOut:
    run = db.get(models.TestRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    # Do not reveal whether a Run belongs to another project. Same-project
    # non-admin members still receive the normal RBAC 403 below.
    if get_project_role(db, run.project_id, identity) is None:
        raise HTTPException(status_code=404, detail="run not found")
    require_audit_read(db, run.project_id, identity)
    return RunDiagnosticsOut(**run_diagnostics(db, run))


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
        observe_run("cancelled", run.source)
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
    record_ci_gate(gate.status)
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
