"""Fail-closed validation for the private release deployment profile."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Final
from urllib.parse import urlparse

from sqlalchemy.engine import make_url

from .config import Settings, get_settings
from .oidc import ensure_release_oidc

RELEASE_CONFIG_VERSION: Final = "release-config-v1"
RELEASE_ENVS: Final = frozenset({"service", "release"})
PLACEHOLDER_VALUES: Final = frozenset(
    {
        "change-me",
        "changeme",
        "local-admin",
        "minioadmin",
        "password",
        "testops-compose-dev-master-key-change-me",
        "testops-dev-only",
        "testops_dev_only",
        "testops-inline-development-key",
        "worker-dev-only",
    }
)


class ReleaseConfigError(ValueError):
    """The release profile is incomplete or unsafe to start."""


def _is_placeholder(value: str | None) -> bool:
    if value is None:
        return True
    normalized = value.strip().lower()
    return (
        not normalized
        or normalized in PLACEHOLDER_VALUES
        or "change-me" in normalized
        or "changeme" in normalized
        or "replace_with" in normalized
    )


def _require_environment(environ: Mapping[str, str], names: tuple[str, ...]) -> None:
    missing = [name for name in names if _is_placeholder(environ.get(name))]
    if missing:
        raise ReleaseConfigError(f"release environment is missing explicit values: {', '.join(missing)}")


def _validate_origin(value: str) -> None:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        raise ReleaseConfigError("WEB_ORIGIN must be an explicit http(s) origin without credentials")
    if parsed.path not in {"", "/"} or parsed.params or parsed.query or parsed.fragment:
        raise ReleaseConfigError("WEB_ORIGIN must not include a path, query, or fragment")


def _validate_url(name: str, value: str, schemes: set[str]) -> None:
    parsed = urlparse(value)
    if parsed.scheme not in schemes or not parsed.netloc:
        allowed = ", ".join(sorted(schemes))
        raise ReleaseConfigError(f"{name} must be an explicit URL using {allowed}")


def _origin(value: str) -> str:
    parsed = urlparse(value)
    return f"{parsed.scheme}://{parsed.netloc}"


def validate_release_settings(settings: Settings | None = None, *, environ: Mapping[str, str] | None = None) -> None:
    """Validate all settings that define the private release boundary.

    Development and test profiles deliberately keep their existing local
    defaults. This function is only called by an explicitly selected service
    or release profile and never silently upgrades a development deployment.
    """

    settings = settings or get_settings()
    environ = os.environ if environ is None else environ
    if settings.app_env.strip().lower() not in RELEASE_ENVS:
        raise ReleaseConfigError("APP_ENV must explicitly be service or release")
    if settings.release_config_version != RELEASE_CONFIG_VERSION:
        raise ReleaseConfigError("RELEASE_CONFIG_VERSION is unsupported")
    if settings.execution_mode != "celery":
        raise ReleaseConfigError("EXECUTION_MODE must be celery in the release profile")

    _require_environment(
        environ,
        (
            "APP_ENV",
            "SERVICE_ROLE",
            "RELEASE_CONFIG_VERSION",
            "EXECUTION_MODE",
            "DATABASE_URL",
            "CELERY_BROKER_URL",
            "CELERY_RESULT_BACKEND",
            "S3_ENDPOINT_URL",
            "S3_ACCESS_KEY",
            "S3_SECRET_KEY",
            "TASK_IMAGE",
            "WEB_ORIGIN",
            "FIXTURE_BASE_URL",
            "TASK_ALLOWED_HOSTS",
            "TASK_CONTAINER_NETWORK",
            "WORKER_SERVICE_TOKEN",
            "SECRET_MASTER_KEY",
            "LOCAL_AUTH_BYPASS",
        "COOKIE_SECURE",
            "AUTH_MODE",
            "OIDC_ISSUER_URL",
            "OIDC_CLIENT_ID",
            "OIDC_CLIENT_SECRET",
            "OIDC_ALLOWED_AUDIENCE",
            "OIDC_REDIRECT_URI",
            "OIDC_POST_LOGOUT_REDIRECT_URI",
            "OIDC_ROLE_CLAIM",
            "OIDC_GROUPS_CLAIM",
            "OIDC_PROJECT_ROLE_MAP",
            "OIDC_SCOPE",
            "OIDC_DISCOVERY_TIMEOUT_SECONDS",
            "OIDC_JWKS_CACHE_SECONDS",
            "BREAK_GLASS_ENABLED",
    ),
    )

    try:
        database_url = make_url(settings.database_url)
    except Exception as exc:
        raise ReleaseConfigError("DATABASE_URL is invalid") from exc
    if database_url.drivername not in {"postgresql", "postgresql+psycopg"} or not database_url.host:
        raise ReleaseConfigError("DATABASE_URL must point to PostgreSQL")
    database_password = database_url.password
    if _is_placeholder(database_password):
        raise ReleaseConfigError("DATABASE_URL must contain an explicit database password")

    _validate_url("CELERY_BROKER_URL", settings.celery_broker_url, {"redis", "rediss"})
    _validate_url("CELERY_RESULT_BACKEND", settings.celery_result_backend, {"redis", "rediss"})
    _validate_url("S3_ENDPOINT_URL", settings.s3_endpoint_url or "", {"http", "https"})
    _validate_url("FIXTURE_BASE_URL", settings.fixture_base_url, {"http", "https"})
    _validate_origin(settings.web_origin)
    issuer = settings.oidc_issuer_url or ""
    issuer_scheme = {"https"}
    parsed_issuer = urlparse(issuer)
    if settings.oidc_allow_insecure_http and parsed_issuer.hostname in {"localhost", "127.0.0.1", "::1", "oidc-provider"}:
        issuer_scheme.add("http")
    _validate_url("OIDC_ISSUER_URL", issuer, issuer_scheme)
    _validate_url("OIDC_REDIRECT_URI", settings.oidc_redirect_uri or "", {"http", "https"})
    _validate_url("OIDC_POST_LOGOUT_REDIRECT_URI", settings.oidc_post_logout_redirect_uri or "", {"http", "https"})
    if _origin(settings.oidc_redirect_uri or "") != _origin(settings.web_origin) or _origin(settings.oidc_post_logout_redirect_uri or "") != _origin(settings.web_origin):
        raise ReleaseConfigError("OIDC redirect URIs must use the configured WEB_ORIGIN")

    if _is_placeholder(settings.s3_access_key) or _is_placeholder(settings.s3_secret_key):
        raise ReleaseConfigError("S3 credentials must not use development placeholders")
    if _is_placeholder(settings.secret_master_key) or _is_placeholder(settings.worker_service_token):
        raise ReleaseConfigError("SECRET_MASTER_KEY and WORKER_SERVICE_TOKEN must be externally injected")
    if settings.service_role not in {"api", "worker", "runtime"}:
        raise ReleaseConfigError("SERVICE_ROLE is unsupported")
    if settings.service_role in {"worker", "runtime"}:
        required_runtime: tuple[str, ...] = ("TASK_RUNTIME_SERVICE_TOKEN", "TASK_RUNTIME_NETWORK", "TASK_IMAGE_ALLOWLIST")
        if settings.service_role == "worker":
            required_runtime += ("TASK_RUNTIME_URL",)
        _require_environment(environ, required_runtime)
        if _is_placeholder(environ.get("TASK_RUNTIME_SERVICE_TOKEN")):
            raise ReleaseConfigError("TASK_RUNTIME_SERVICE_TOKEN must be externally injected")
    if settings.local_auth_bypass:
        raise ReleaseConfigError("LOCAL_AUTH_BYPASS must be false in the release profile")
    if not settings.cookie_secure:
        raise ReleaseConfigError("COOKIE_SECURE must be true in the release profile")
    try:
        ensure_release_oidc(settings)
    except ValueError as exc:
        raise ReleaseConfigError(str(exc)) from exc
    if settings.break_glass_enabled and _is_placeholder(settings.break_glass_username):
        raise ReleaseConfigError("BREAK_GLASS_USERNAME must identify an explicit existing user")
    if settings.auth_mode != "oidc":
        raise ReleaseConfigError("AUTH_MODE must be oidc in the release profile")
    if not settings.task_container_network or _is_placeholder(settings.task_container_network):
        raise ReleaseConfigError("TASK_CONTAINER_NETWORK must be explicit")
    if settings.service_role == "worker":
        _validate_url("TASK_RUNTIME_URL", settings.task_runtime_url, {"http", "https"})
        if urlparse(settings.task_runtime_url).hostname != "task-runtime":
            raise ReleaseConfigError("TASK_RUNTIME_URL must target the internal task-runtime service")
    hosts = [host.strip() for host in settings.task_allowed_hosts.split(",") if host.strip()]
    if not hosts or any(host == "*" or "/" in host or "://" in host for host in hosts):
        raise ReleaseConfigError("TASK_ALLOWED_HOSTS must contain explicit host names")
    image_ref = settings.task_image.rsplit("/", 1)[-1]
    if _is_placeholder(settings.task_image) or settings.task_image.endswith(":latest") or (":" not in image_ref and "@" not in image_ref):
        raise ReleaseConfigError("TASK_IMAGE must include an explicit tag or digest and cannot use latest")
    allowed_images = {item.strip() for item in environ.get("TASK_IMAGE_ALLOWLIST", "").split(",") if item.strip()}
    if settings.service_role in {"worker", "runtime"} and settings.task_image not in allowed_images:
        raise ReleaseConfigError("TASK_IMAGE must be present in TASK_IMAGE_ALLOWLIST")

    secrets = {
        "database password": database_password,
        "S3 secret": settings.s3_secret_key,
        "SECRET_MASTER_KEY": settings.secret_master_key,
        "WORKER_SERVICE_TOKEN": settings.worker_service_token,
    }
    values = [value for value in secrets.values() if value is not None]
    if len(values) != len(set(values)):
        raise ReleaseConfigError("database, storage, master, and Worker credentials must be distinct")
    oidc_secrets = [settings.oidc_client_secret, settings.secret_master_key, settings.worker_service_token]
    if len([value for value in oidc_secrets if value]) != len({value for value in oidc_secrets if value}):
        raise ReleaseConfigError("OIDC client, master, and Worker credentials must be distinct")


def assert_release_settings() -> None:
    """Raise a generic startup error instead of starting an unsafe service."""

    validate_release_settings()
