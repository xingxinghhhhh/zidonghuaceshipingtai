"""Validate the private release Compose deployment and rollback baseline."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOT = (ROOT.parent / "runtime").resolve()
RELEASE_COMPOSE = ROOT / "infra" / "docker-compose.release.yml"
COMPOSE = ROOT / "docker-compose.yml"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _run(command: list[str], *, env: dict[str, str], check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if check and result.returncode != 0:
        raise AssertionError(f"release command failed with exit code {result.returncode}: {command[1:4]}\n{result.stderr[-4000:]}")
    return result


def _compose(project: str, env_file: Path, *args: str) -> list[str]:
    return [
        "docker",
        "compose",
        "-p",
        project,
        "--env-file",
        str(env_file),
        "-f",
        str(COMPOSE),
        "-f",
        str(RELEASE_COMPOSE),
        *args,
    ]


def _port(project: str, env_file: Path, service: str, container_port: int) -> int:
    result = _run(_compose(project, env_file, "port", service, str(container_port)), env=os.environ.copy())
    value = result.stdout.strip().splitlines()[-1]
    return int(value.rsplit(":", 1)[1])


def _wait_status(url: str, expected: int = 200, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=3).status_code == expected:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise AssertionError(f"timed out waiting for {url}={expected}")


def _write_env(path: Path, values: dict[str, str]) -> None:
    path.write_text("\n".join(f"{key}={value}" for key, value in values.items()) + "\n", encoding="utf-8")


def _release_values(project: str) -> dict[str, str]:
    suffix = uuid4().hex
    database_password = f"db-{suffix}"
    minio_password = f"s3-{suffix}"
    master_key = f"master-{suffix}"
    worker_token = f"worker-{suffix}"
    runtime_token = f"runtime-{suffix}"
    task_image = f"testops-release-worker:{suffix[:12]}"
    api_port = _free_port()
    return {
        "APP_ENV": "release",
        "SERVICE_ROLE": "worker",
        "RELEASE_CONFIG_VERSION": "release-config-v1",
        "EXECUTION_MODE": "celery",
        "POSTGRES_DB": "testops",
        "POSTGRES_USER": "release_user",
        "POSTGRES_PASSWORD": database_password,
        "DATABASE_URL": f"postgresql+psycopg://release_user:{database_password}@postgres:5432/testops",
        "CELERY_BROKER_URL": "redis://redis:6379/0",
        "CELERY_RESULT_BACKEND": "redis://redis:6379/1",
        "MINIO_ROOT_USER": f"release_{suffix[:10]}",
        "MINIO_ROOT_PASSWORD": minio_password,
        "S3_ENDPOINT_URL": "http://minio:9000",
        "S3_ACCESS_KEY": f"release_{suffix[:10]}",
        "S3_SECRET_KEY": minio_password,
        "S3_BUCKET": "testops-artifacts",
        "SECRET_MASTER_KEY": master_key,
        "WORKER_SERVICE_TOKEN": worker_token,
        "TASK_RUNTIME_SERVICE_TOKEN": runtime_token,
        "WEB_ORIGIN": "https://testops-release.internal",
        "NEXT_PUBLIC_API_BASE_URL": f"http://127.0.0.1:{api_port}",
        "FIXTURE_BASE_URL": "http://fixture:8010",
        "TASK_ALLOWED_HOSTS": "fixture",
        "TASK_IMAGE": task_image,
        "TASK_IMAGE_ALLOWLIST": task_image,
        "TASK_CONTAINER_NETWORK": f"{project}_runtime_net",
        "TASK_RUNTIME_NETWORK": f"{project}_runtime_net",
        "TASK_RUNTIME_URL": "http://task-runtime:8081",
        "TASK_RUNTIME_MAX_INPUT_BYTES": "1048576",
        "LOCAL_AUTH_BYPASS": "false",
        "COOKIE_SECURE": "true",
        "AUTH_MODE": "oidc",
        "OIDC_ISSUER_URL": "https://idp-release.invalid",
        "OIDC_CLIENT_ID": "testops-release",
        "OIDC_CLIENT_SECRET": f"oidc-{suffix}",
        "OIDC_ALLOWED_AUDIENCE": "testops",
        "OIDC_REDIRECT_URI": "https://testops-release.internal/api/v1/auth/oidc/callback",
        "OIDC_POST_LOGOUT_REDIRECT_URI": "https://testops-release.internal/login",
        "OIDC_ROLE_CLAIM": "roles",
        "OIDC_GROUPS_CLAIM": "groups",
        "OIDC_PROJECT_ROLE_MAP": "{}",
        "OIDC_SCOPE": "openid profile email",
        "OIDC_DISCOVERY_TIMEOUT_SECONDS": "2",
        "OIDC_JWKS_CACHE_SECONDS": "60",
        "BREAK_GLASS_ENABLED": "true",
        "BREAK_GLASS_USERNAME": "release-smoke-admin",
        "POSTGRES_PORT": str(_free_port()),
        "REDIS_PORT": str(_free_port()),
        "MINIO_PORT": str(_free_port()),
        "MINIO_CONSOLE_PORT": str(_free_port()),
        "FIXTURE_PORT": str(_free_port()),
        "API_PORT": str(api_port),
        "WEB_PORT": str(_free_port()),
        "PROMETHEUS_PORT": str(_free_port()),
    }


def main() -> None:
    stamp = uuid4().hex
    project = f"testops-release-{stamp[:12]}"
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="testops-release-", dir=RUNTIME_ROOT))
    env_file = work_dir / "release.env"
    manifest = work_dir / "release-manifest.json"
    values = _release_values(project)
    release_env = os.environ.copy()
    release_env.update(values)
    _write_env(env_file, values)
    compose = _compose(project, env_file)
    api_url = ""
    project_id = ""
    try:
        _run([*compose, "config", "--quiet"], env=release_env)
        _run([*compose, "build", "api", "worker", "web"], env=release_env)
        _run([*compose, "up", "-d"], env=release_env)
        api_port = _port(project, env_file, "api", 8000)
        api_url = f"http://127.0.0.1:{api_port}"
        _wait_status(f"{api_url}/healthz")
        _wait_status(f"{api_url}/readyz")

        bootstrap_password = f"Release-{uuid4().hex}-A1!"
        # Re-run with the password through stdin without ever putting it in a
        # command line or a captured diagnostic.
        bootstrap = subprocess.run(
            [*compose, "exec", "-T", "api", "python", "-m", "backend.app.bootstrap", "--username", "release-smoke-admin", "--password-stdin"],
            cwd=ROOT,
            env=release_env,
            input=f"{bootstrap_password}\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if bootstrap.returncode != 0:
            raise AssertionError("release bootstrap failed")

        with httpx.Client(base_url=api_url, timeout=15) as client:
            login = client.post("/api/v1/auth/login", json={"username": "release-smoke-admin", "password": bootstrap_password})
            if login.status_code != 200:
                raise AssertionError("release login failed")
            session = client.cookies.get("testops_session")
            csrf = client.cookies.get("testops_csrf")
            if not session or not csrf:
                raise AssertionError("release login did not issue session cookies")
            # Secure cookies are intentionally enabled in release mode. The
            # local smoke talks to the isolated HTTP port and passes the cookie
            # explicitly, just as a TLS reverse proxy would deliver it.
            client.cookies.set("testops_session", session)
            client.cookies.set("testops_csrf", csrf)
            created = client.post("/api/v1/projects", json={"name": f"Release smoke {stamp}"})
            if created.status_code != 201:
                raise AssertionError("release project creation failed")
            project_id = str(created.json()["id"])
            environment = client.post(
                f"/api/v1/projects/{project_id}/environments",
                json={"name": "fixture", "base_url": "http://fixture:8010"},
            )
            if environment.status_code != 201:
                raise AssertionError("release environment creation failed")
            case = client.post(
                f"/api/v1/projects/{project_id}/test-cases",
                json={"name": "health", "payload": {"method": "GET", "url": "/health", "assertions": [{"type": "status_code", "expected": 200}]}},
            )
            if case.status_code != 201:
                raise AssertionError("release test case creation failed")
            run = client.post(
                f"/api/v1/projects/{project_id}/runs",
                json={"environment_id": environment.json()["id"], "test_case_version_id": case.json()["versions"][0]["id"], "idempotency_key": f"release-{stamp}"},
            )
            if run.status_code != 201:
                raise AssertionError("release run submission failed")
            run_id = str(run.json()["id"])
            report: dict[str, Any] = {}
            for _ in range(120):
                report = client.get(f"/api/v1/runs/{run_id}").json()
                if report.get("status") in {"passed", "failed", "timeout", "infra_error", "evidence_incomplete", "cancelled"}:
                    break
                time.sleep(0.5)
            if report.get("status") != "passed" or len(report.get("artifacts", [])) != 4:
                raise AssertionError("release API run did not pass with four artifacts")

        manifest_result = _run(
            [
                "python",
                "scripts/release_manifest.py",
                "--output",
                str(manifest),
                "--compose-file",
                str(COMPOSE),
                "--compose-file",
                str(RELEASE_COMPOSE),
                "--env-file",
                str(env_file),
                "--project-name",
                project,
                "--alembic-head",
            "0012_oidc_identity",
                "--image",
                values["TASK_IMAGE"],
            ],
            env=release_env,
        )
        if json.loads(manifest_result.stdout)["status"] != "passed":
            raise AssertionError("release manifest was not created")
        manifest_text = manifest.read_text(encoding="utf-8")
        if any(secret in manifest_text for secret in (values["POSTGRES_PASSWORD"], values["MINIO_ROOT_PASSWORD"], values["SECRET_MASTER_KEY"], values["WORKER_SERVICE_TOKEN"])):
            raise AssertionError("release manifest contains a secret")

        invalid_env = release_env.copy()
        invalid_env.pop("SECRET_MASTER_KEY", None)
        invalid = _run(["python", "scripts/release_config_check.py"], env=invalid_env, check=False)
        if invalid.returncode == 0:
            raise AssertionError("release config accepted missing Secret Master Key")

        # A rollback rehearsal uses the already recorded release image/config,
        # stops only this explicit project, and proves historical data remains
        # readable after the previous release is brought back.
        _run([*compose, "stop", "api", "worker", "web"], env=release_env)
        _run([*compose, "up", "-d", "api", "worker", "web"], env=release_env)
        _wait_status(f"{api_url}/readyz")
        with httpx.Client(base_url=api_url, cookies={"testops_session": session}, timeout=15) as client:
            if client.get(f"/api/v1/projects/{project_id}").status_code != 200:
                raise AssertionError("historical project is not readable after rollback rehearsal")
        print(json.dumps({"status": "passed", "config_contract": "pass", "migration_startup_gate": "pass", "release_smoke": "pass", "fail_closed": "pass", "rollback_smoke": "pass", "source_project_preserved": "pass"}, ensure_ascii=False))
    finally:
        _run([*compose, "down", "-v", "--remove-orphans"], env=release_env, check=False)
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
