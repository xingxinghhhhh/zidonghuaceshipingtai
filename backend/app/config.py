from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    service_role: str = "api"
    database_url: str = "sqlite:///./testops.db"
    artifact_root: str = "./.artifacts"
    artifact_backend: str = "local"
    execution_mode: str = "inline"
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    worker_lease_seconds: int = 30
    worker_heartbeat_interval_seconds: int = 5
    worker_id: str = "celery-worker-1"
    task_image: str = "enterprise-testops-platform-worker"
    task_container_network: str | None = None
    task_cpu_limit: int = 500_000_000
    task_memory_limit: str = "256m"
    task_pids_limit: int = 64
    task_timeout_grace_seconds: int = 5
    task_allowed_hosts: str = "fixture"
    task_runtime_url: str = "http://task-runtime:8081"
    task_runtime_service_token: str = "task-runtime-dev-only"
    task_image_allowlist: str = "enterprise-testops-platform-worker"
    task_runtime_network: str | None = None
    task_runtime_max_input_bytes: int = 1_048_576
    s3_endpoint_url: str | None = None
    s3_bucket: str = "testops-artifacts"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    s3_region: str = "us-east-1"
    api_base_url: str = "http://localhost:8000"
    web_origin: str = "http://localhost:3000"
    fixture_base_url: str = "http://localhost:8010"
    session_cookie_name: str = "testops_session"
    csrf_cookie_name: str = "testops_csrf"
    session_ttl_seconds: int = 28_800
    cookie_secure: bool = False
    password_min_length: int = 12
    auth_rate_limit_attempts: int = 10
    auth_rate_limit_window_seconds: int = 300
    worker_service_token: str = "worker-dev-only"
    secret_master_key: str | None = None
    local_auth_bypass: bool = False
    release_config_version: str = "release-config-v1"
    auth_mode: str = "local"
    oidc_issuer_url: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_allowed_audience: str | None = None
    oidc_redirect_uri: str | None = None
    oidc_post_logout_redirect_uri: str | None = None
    oidc_role_claim: str = "roles"
    oidc_groups_claim: str = "groups"
    oidc_project_claim: str | None = None
    oidc_project_role_map: str = "{}"
    oidc_scope: str = "openid profile email"
    oidc_discovery_timeout_seconds: float = 5.0
    oidc_jwks_cache_seconds: int = 300
    oidc_allow_insecure_http: bool = False
    break_glass_enabled: bool = False
    break_glass_username: str | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
