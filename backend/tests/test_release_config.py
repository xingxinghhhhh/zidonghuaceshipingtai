from __future__ import annotations

from typing import Any

import pytest

from backend.app.config import Settings
from backend.app.release import ReleaseConfigError, validate_release_settings


def _valid_settings(**overrides: object) -> tuple[Settings, dict[str, str]]:
    values: dict[str, Any] = {
        "app_env": "release",
        "service_role": "worker",
        "release_config_version": "release-config-v1",
        "execution_mode": "celery",
        "database_url": "postgresql+psycopg://release_user:db-secret@postgres:5432/testops",
        "celery_broker_url": "redis://redis:6379/0",
        "celery_result_backend": "redis://redis:6379/1",
        "s3_endpoint_url": "http://minio:9000",
        "s3_access_key": "release-minio-user",
        "s3_secret_key": "storage-secret",
        "web_origin": "https://testops.example.internal",
        "fixture_base_url": "http://fixture:8010",
        "task_allowed_hosts": "fixture",
        "task_container_network": "testops-release_default",
        "task_runtime_network": "testops-release_runtime_net",
        "task_runtime_url": "http://task-runtime:8081",
        "task_image": "enterprise-testops-platform-worker:release-test",
        "worker_service_token": "worker-secret",
        "task_runtime_service_token": "runtime-secret",
        "secret_master_key": "master-secret",
        "local_auth_bypass": False,
        "cookie_secure": True,
        "auth_mode": "oidc",
        "oidc_issuer_url": "https://idp.example.internal",
        "oidc_client_id": "testops",
        "oidc_client_secret": "oidc-secret",
        "oidc_allowed_audience": "testops",
        "oidc_redirect_uri": "https://testops.example.internal/api/v1/auth/oidc/callback",
        "oidc_post_logout_redirect_uri": "https://testops.example.internal/login",
        "oidc_role_claim": "roles",
        "oidc_groups_claim": "groups",
        "oidc_project_role_map": "{}",
        "oidc_scope": "openid profile email",
        "oidc_discovery_timeout_seconds": 5,
        "oidc_jwks_cache_seconds": 300,
        "break_glass_enabled": False,
    }
    values.update(overrides)
    environment = {
        "APP_ENV": "release",
        "RELEASE_CONFIG_VERSION": "release-config-v1",
        "EXECUTION_MODE": "celery",
        "DATABASE_URL": str(values["database_url"]),
        "CELERY_BROKER_URL": "redis://redis:6379/0",
        "CELERY_RESULT_BACKEND": "redis://redis:6379/1",
        "S3_ENDPOINT_URL": "http://minio:9000",
        "S3_ACCESS_KEY": "release-minio-user",
        "S3_SECRET_KEY": "storage-secret",
        "TASK_IMAGE": "enterprise-testops-platform-worker:release-test",
        "SERVICE_ROLE": "worker",
        "TASK_IMAGE_ALLOWLIST": "enterprise-testops-platform-worker:release-test",
        "TASK_RUNTIME_SERVICE_TOKEN": "runtime-secret",
        "WEB_ORIGIN": "https://testops.example.internal",
        "FIXTURE_BASE_URL": "http://fixture:8010",
        "TASK_ALLOWED_HOSTS": "fixture",
        "TASK_CONTAINER_NETWORK": "testops-release_default",
        "TASK_RUNTIME_NETWORK": "testops-release_runtime_net",
        "TASK_RUNTIME_URL": "http://task-runtime:8081",
        "WORKER_SERVICE_TOKEN": "worker-secret",
        "SECRET_MASTER_KEY": "master-secret",
        "LOCAL_AUTH_BYPASS": "false",
        "COOKIE_SECURE": "true",
        "AUTH_MODE": "oidc",
        "OIDC_ISSUER_URL": "https://idp.example.internal",
        "OIDC_CLIENT_ID": "testops",
        "OIDC_CLIENT_SECRET": "oidc-secret",
        "OIDC_ALLOWED_AUDIENCE": "testops",
        "OIDC_REDIRECT_URI": "https://testops.example.internal/api/v1/auth/oidc/callback",
        "OIDC_POST_LOGOUT_REDIRECT_URI": "https://testops.example.internal/login",
        "OIDC_ROLE_CLAIM": "roles",
        "OIDC_GROUPS_CLAIM": "groups",
        "OIDC_PROJECT_ROLE_MAP": "{}",
        "OIDC_SCOPE": "openid profile email",
        "OIDC_DISCOVERY_TIMEOUT_SECONDS": "5",
        "OIDC_JWKS_CACHE_SECONDS": "300",
        "BREAK_GLASS_ENABLED": "false",
    }
    return Settings(**values), environment


def test_release_configuration_accepts_explicit_safe_values() -> None:
    settings, environment = _valid_settings()
    validate_release_settings(settings, environ=environment)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("secret_master_key", None),
        ("worker_service_token", "worker-dev-only"),
        ("s3_secret_key", "minioadmin"),
        ("task_allowed_hosts", "*"),
        ("cookie_secure", False),
        ("local_auth_bypass", True),
    ],
)
def test_release_configuration_rejects_unsafe_values(field: str, value: object) -> None:
    settings, environment = _valid_settings(**{field: value})
    if field == "secret_master_key":
        environment["SECRET_MASTER_KEY"] = ""
    elif field == "worker_service_token":
        environment["WORKER_SERVICE_TOKEN"] = str(value)
    elif field == "s3_secret_key":
        environment["S3_SECRET_KEY"] = str(value)
    elif field == "task_allowed_hosts":
        environment["TASK_ALLOWED_HOSTS"] = str(value)
    elif field == "cookie_secure":
        environment["COOKIE_SECURE"] = "false"
    elif field == "local_auth_bypass":
        environment["LOCAL_AUTH_BYPASS"] = "true"
    with pytest.raises(ReleaseConfigError):
        validate_release_settings(settings, environ=environment)


def test_release_configuration_rejects_duplicate_credentials() -> None:
    settings, environment = _valid_settings(worker_service_token="db-secret")
    environment["WORKER_SERVICE_TOKEN"] = "db-secret"
    with pytest.raises(ReleaseConfigError, match="distinct"):
        validate_release_settings(settings, environ=environment)


def test_development_configuration_is_not_implicitly_promoted() -> None:
    settings, environment = _valid_settings(app_env="development")
    environment["APP_ENV"] = "development"
    with pytest.raises(ReleaseConfigError, match="APP_ENV"):
        validate_release_settings(settings, environ=environment)


def test_release_configuration_fails_closed_without_oidc() -> None:
    settings, environment = _valid_settings()
    environment.pop("OIDC_CLIENT_SECRET")
    with pytest.raises(ReleaseConfigError, match="OIDC_CLIENT_SECRET"):
        validate_release_settings(settings, environ=environment)


def test_release_configuration_allows_only_explicit_test_http_provider() -> None:
    settings, environment = _valid_settings(oidc_issuer_url="http://oidc-provider:8081", oidc_allow_insecure_http=True)
    environment["OIDC_ISSUER_URL"] = "http://oidc-provider:8081"
    validate_release_settings(settings, environ=environment)
