from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .redaction import contains_forbidden_execution_key


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectCreate(StrictModel):
    name: str = Field(min_length=1, max_length=120)


class ProjectOut(StrictModel):
    id: str
    name: str
    owner_actor: str
    owner_user_id: str | None = None
    created_at: datetime


class LoginRequest(StrictModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=512)


class UserOut(StrictModel):
    id: str
    username: str
    platform_role: str | None
    active: bool
    created_at: datetime


class MemberCreate(StrictModel):
    username: str = Field(min_length=1, max_length=120)
    role: Literal["project_admin", "tester", "viewer"]


class MemberOut(StrictModel):
    project_id: str
    user_id: str
    username: str
    role: Literal["project_admin", "tester", "viewer"]


class PlatformUserCreate(StrictModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=12, max_length=512)
    platform_role: Literal["platform_admin"] | None = None


class EnvironmentCreate(StrictModel):
    name: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=1, max_length=500)
    variables: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True

    @model_validator(mode="after")
    def require_http_base_url(self) -> "EnvironmentCreate":
        parsed = urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("base_url must be an http(s) URL without embedded credentials")
        return self


class EnvironmentOut(StrictModel):
    id: str
    project_id: str
    name: str
    base_url: str
    variables: dict[str, str]
    enabled: bool
    created_at: datetime


class EnvironmentVariablePut(StrictModel):
    value: str = Field(max_length=10000)


class EnvironmentVariableOut(StrictModel):
    name: str
    value: str
    value_type: Literal["plain"] = "plain"
    updated_at: datetime


class EnvironmentSecretPut(StrictModel):
    value: str = Field(min_length=1, max_length=10000)


class EnvironmentSecretOut(StrictModel):
    name: str
    configured: Literal[True] = True
    updated_at: datetime


class Assertion(StrictModel):
    type: Literal["status_code"]
    expected: int = Field(ge=100, le=599)


class ApiCaseV1(StrictModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    url: str = Field(min_length=1, max_length=1000)
    headers: dict[str, str] = Field(default_factory=dict)
    query: dict[str, str] = Field(default_factory=dict)
    body: Any | None = None
    assertions: list[Assertion] = Field(default_factory=list)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    credential_refs: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def reject_inline_secrets(self) -> "ApiCaseV1":
        if not self.url.startswith("/") or self.url.startswith("//"):
            raise ValueError("url must be a relative path under the selected environment")
        if "\\" in self.url or "/../" in f"/{self.url.lstrip('/')}/":
            raise ValueError("url must not contain filesystem-style traversal")
        forbidden_key = contains_forbidden_execution_key(self.body)
        if forbidden_key is not None:
            raise ValueError(f"declarative API cases cannot contain execution field: {forbidden_key}")
        sensitive = {"authorization", "cookie", "set-cookie", "password", "token", "secret", "api-key", "api_key"}
        for key, value in self.headers.items():
            if key.lower() in sensitive and value:
                raise ValueError("sensitive headers must use credential_refs")
        return self


def _reject_reference_concatenation(value: Any) -> None:
    if isinstance(value, str) and "{{" in value:
        if not (value.startswith("{{") and value.endswith("}}") and value.count("{{") == 1 and value.count("}}") == 1):
            raise ValueError("variable references must occupy a complete scalar value")
    elif isinstance(value, list):
        for item in value:
            _reject_reference_concatenation(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if "{{" in str(key):
                raise ValueError("variables cannot be used as JSON field names")
            _reject_reference_concatenation(item)


class ApiCaseV2(StrictModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    url: str = Field(min_length=1, max_length=1000)
    headers: dict[str, str] = Field(default_factory=dict)
    query: dict[str, str] = Field(default_factory=dict)
    body: Any | None = None
    assertions: list[Assertion] = Field(default_factory=list)
    timeout_seconds: int = Field(default=30, ge=1, le=300)

    @model_validator(mode="after")
    def validate_references(self) -> "ApiCaseV2":
        if not self.url.startswith("/") or self.url.startswith("//"):
            raise ValueError("url must be a relative path under the selected environment")
        if "{{" in self.url or "\\" in self.url or "/../" in f"/{self.url.lstrip('/')}/":
            raise ValueError("url cannot contain variable references or traversal")
        if contains_forbidden_execution_key(self.body) is not None:
            raise ValueError("declarative API cases cannot contain execution fields")
        _reject_reference_concatenation(self.headers)
        _reject_reference_concatenation(self.query)
        _reject_reference_concatenation(self.body)
        return self


class TestCaseCreate(StrictModel):
    name: str = Field(min_length=1, max_length=160)
    schema_version: Literal["api-case-v1", "api-case-v2"] = "api-case-v1"
    payload: ApiCaseV1 | ApiCaseV2

    @model_validator(mode="before")
    @classmethod
    def parse_schema_payload(cls, value: Any) -> Any:
        if isinstance(value, dict) and value.get("schema_version") == "api-case-v2":
            value = dict(value)
            value["payload"] = ApiCaseV2.model_validate(value["payload"])
        return value

    @model_validator(mode="after")
    def ensure_schema_payload(self) -> "TestCaseCreate":
        expected = ApiCaseV2 if self.schema_version == "api-case-v2" else ApiCaseV1
        if not isinstance(self.payload, expected):
            raise TypeError("schema_version does not match payload contract")
        return self


class TestCaseVersionCreate(StrictModel):
    schema_version: Literal["api-case-v1", "api-case-v2"] = "api-case-v1"
    payload: ApiCaseV1 | ApiCaseV2

    @model_validator(mode="before")
    @classmethod
    def parse_schema_payload(cls, value: Any) -> Any:
        if isinstance(value, dict) and value.get("schema_version") == "api-case-v2":
            value = dict(value)
            value["payload"] = ApiCaseV2.model_validate(value["payload"])
        return value

    @model_validator(mode="after")
    def ensure_schema_payload(self) -> "TestCaseVersionCreate":
        expected = ApiCaseV2 if self.schema_version == "api-case-v2" else ApiCaseV1
        if not isinstance(self.payload, expected):
            raise TypeError("schema_version does not match payload contract")
        return self


class TestCaseVersionOut(StrictModel):
    id: str
    test_case_id: str
    version: int
    schema_version: str
    payload: ApiCaseV1 | ApiCaseV2
    created_at: datetime


class TestCaseOut(StrictModel):
    id: str
    project_id: str
    name: str
    versions: list[TestCaseVersionOut]
    created_at: datetime


class TestPlanCreate(StrictModel):
    name: str = Field(min_length=1, max_length=160)


class TestPlanVersionCreate(StrictModel):
    pass


class PlanItemCreate(StrictModel):
    ordinal: int = Field(ge=1, le=10000)
    test_case_version_id: str
    enabled: bool = True


class PlanItemOut(StrictModel):
    id: str
    plan_version_id: str
    ordinal: int
    test_case_version_id: str
    enabled: bool
    created_at: datetime


class TestPlanVersionOut(StrictModel):
    id: str
    test_plan_id: str
    version: int
    status: Literal["draft", "published"]
    content_hash: str | None
    created_at: datetime
    published_at: datetime | None
    items: list[PlanItemOut] = Field(default_factory=list)


class TestPlanOut(StrictModel):
    id: str
    project_id: str
    name: str
    created_at: datetime
    versions: list[TestPlanVersionOut] = Field(default_factory=list)


class RunCreate(StrictModel):
    environment_id: str
    test_case_version_id: str
    requested_by: str = Field(default="local-admin", min_length=1, max_length=120)
    idempotency_key: str = Field(min_length=1, max_length=200)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    executor_kind: Literal["api"] = "api"


CI_SCOPE_VALUES = Literal["run:submit", "run:read"]


class CITokenCreate(StrictModel):
    name: str = Field(min_length=1, max_length=120)
    scopes: list[CI_SCOPE_VALUES] = Field(default=["run:submit", "run:read"], min_length=1)
    expires_at: datetime | None = None

    @model_validator(mode="after")
    def normalize_scopes(self) -> "CITokenCreate":
        if len(set(self.scopes)) != len(self.scopes):
            raise ValueError("scopes must be unique")
        self.scopes = sorted(self.scopes)
        return self


class CITokenOut(StrictModel):
    id: str
    project_id: str
    name: str
    scopes: list[CI_SCOPE_VALUES]
    expires_at: datetime | None
    revoked_at: datetime | None
    created_by_user_id: str
    created_at: datetime
    last_used_at: datetime | None


class CITokenCreated(CITokenOut):
    token: str


class CIRunCreate(StrictModel):
    environment_id: str
    test_case_version_id: str
    idempotency_key: str = Field(min_length=1, max_length=200)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    executor_kind: Literal["api"] = "api"
    source: str | None = Field(default=None, min_length=1, max_length=200)
    ref: str | None = Field(default=None, min_length=1, max_length=200)
    commit: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def reject_sensitive_ci_metadata(self) -> "CIRunCreate":
        values = (self.idempotency_key, self.source, self.ref, self.commit)
        normalized = " ".join(value.lower() for value in values if value is not None)
        if any(marker in normalized for marker in ("tst_ci_", "bearer ", "password", "secret", "token=")):
            raise ValueError("CI metadata must not contain credentials")
        return self


class PlanRunCreate(StrictModel):
    environment_id: str
    plan_version_id: str
    idempotency_key: str = Field(min_length=1, max_length=200)


class CIPlanRunCreate(StrictModel):
    environment_id: str
    plan_version_id: str
    idempotency_key: str = Field(min_length=1, max_length=200)
    source: str | None = Field(default=None, min_length=1, max_length=200)
    ref: str | None = Field(default=None, min_length=1, max_length=200)
    commit: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def reject_sensitive_ci_metadata(self) -> "CIPlanRunCreate":
        values = (self.idempotency_key, self.source, self.ref, self.commit)
        normalized = " ".join(value.lower() for value in values if value is not None)
        if any(marker in normalized for marker in ("tst_ci_", "bearer ", "password", "secret", "token=")):
            raise ValueError("CI metadata must not contain credentials")
        return self


class QualityGateOut(StrictModel):
    run_id: str
    run_status: str
    status: Literal["pending", "passed", "failed"]
    reason: str


class AttemptOut(StrictModel):
    id: str
    attempt_number: int
    status: str
    worker_id: str | None
    lease_id: str | None
    leased_at: datetime | None
    heartbeat_at: datetime | None
    error_code: str | None
    started_at: datetime | None
    finished_at: datetime | None


class ArtifactOut(StrictModel):
    id: str
    kind: str
    object_key: str
    sha256: str
    byte_size: int
    content_type: str
    created_at: datetime


class AuditOut(StrictModel):
    id: str
    actor: str
    actor_user_id: str | None = None
    action: str
    resource_type: str
    resource_id: str
    metadata: dict[str, Any]
    created_at: datetime


class DiagnosticErrorOut(StrictModel):
    error_code: str
    count: int


class DiagnosticsSummaryOut(StrictModel):
    generated_at: datetime
    project_id: str
    runs_by_status: dict[str, int]
    plan_runs_by_status: dict[str, int]
    workers: dict[str, int]
    queue_depth: int
    recent_errors: list[DiagnosticErrorOut]


class DiagnosticFailureOut(StrictModel):
    run_id: str
    attempt_id: str
    attempt_number: int
    status: str
    error_code: str | None
    worker_id: str | None
    started_at: datetime | None
    finished_at: datetime | None


class RunDiagnosticAttemptOut(StrictModel):
    attempt_id: str
    attempt_number: int
    status: str
    worker_id: str | None
    error_code: str | None
    started_at: datetime | None
    finished_at: datetime | None
    heartbeat_at: datetime | None


class RunDiagnosticsOut(StrictModel):
    run_id: str
    project_id: str
    status: str
    stage: str
    current_error_code: str | None
    attempts: list[RunDiagnosticAttemptOut]
    artifact_count: int


class RunOut(StrictModel):
    id: str
    project_id: str
    environment_id: str
    test_case_version_id: str
    status: str
    idempotency_key: str
    requested_by: str
    executor_kind: str
    timeout_seconds: int
    source: str | None
    ref: str | None
    commit: str | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None
    attempts: list[AttemptOut] = Field(default_factory=list)
    artifacts: list[ArtifactOut] = Field(default_factory=list)


class PlanRunItemOut(StrictModel):
    id: str
    plan_item_id: str
    ordinal: int
    test_case_version_id: str
    enabled: bool
    status: str
    test_run_id: str | None
    run: RunOut | None = None
    error_code: str | None = None


class PlanRunOut(StrictModel):
    id: str
    project_id: str
    plan_version_id: str
    environment_id: str
    status: str
    idempotency_key: str
    requested_by: str
    executor_kind: str
    source: str | None
    ref: str | None
    commit: str | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None
    items: list[PlanRunItemOut] = Field(default_factory=list)


class PlanGateFailure(StrictModel):
    plan_item_id: str
    ordinal: int
    test_run_id: str | None
    status: str
    error_code: str | None


class PlanQualityGateOut(StrictModel):
    plan_run_id: str
    plan_status: str
    status: Literal["pending", "passed", "failed"]
    reason: str
    total: int
    passed: int
    failed: int
    cancelled: int
    failures: list[PlanGateFailure] = Field(default_factory=list)


class WorkerRegister(StrictModel):
    worker_id: str = Field(min_length=1, max_length=120)
    protocol_version: str = "worker-v1"
    capabilities: list[str] = Field(default_factory=lambda: ["api"])


class WorkerHeartbeat(StrictModel):
    worker_id: str
    status: Literal["online", "draining", "offline"] = "online"
