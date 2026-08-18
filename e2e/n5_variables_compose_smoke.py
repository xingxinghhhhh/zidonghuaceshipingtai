from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from typing import Any
from uuid import UUID

import httpx
import redis

BASE = os.getenv("TESTOPS_API_BASE", "http://localhost:8000")
ADMIN_PASSWORD = os.environ["TESTOPS_ADMIN_PASSWORD"]
TERMINAL = {"passed", "failed", "timeout", "cancelled", "infra_error", "evidence_incomplete"}


def main() -> None:
    admin = httpx.Client(base_url=BASE, timeout=15)
    assert admin.post("/api/v1/auth/login", json={"username": "n5-smoke-admin", "password": ADMIN_PASSWORD}).status_code == 200
    stamp = time.time_ns()
    secret_value = f"n5-compose-secret-{stamp}"
    project = admin.post("/api/v1/projects", json={"name": f"N5 Variables Smoke {stamp}"}).json()
    project_id = project["id"]
    environment = admin.post(f"/api/v1/projects/{project_id}/environments", json={"name": "fixture", "base_url": "http://fixture:8010", "variables": {"tenant": "acme"}}).json()
    env_id = environment["id"]
    assert environment["variables"] == {"tenant": "acme"}

    secret_response = admin.put(f"/api/v1/environments/{env_id}/secrets/api_token", json={"value": secret_value})
    assert secret_response.status_code == 200 and secret_value not in secret_response.text
    assert secret_value not in admin.get(f"/api/v1/environments/{env_id}/secrets").text
    assert admin.get(f"/api/v1/environments/{env_id}/variables").json()[0]["value"] == "acme"

    v2_version = _create_v2_case(admin, project_id, "secret-echo", "api_token")
    run = _submit_run(admin, project_id, env_id, v2_version, f"v2-{stamp}")
    report = _wait_run(admin, run["id"])
    assert report["status"] == "passed", report
    assert len(report["artifacts"]) == 4
    response_artifact = next(item for item in report["artifacts"] if item["kind"] == "request-response.json")
    response_body = json.loads(admin.get(f"/api/v1/artifacts/{response_artifact['id']}/download").content)
    assert response_body["response"]["body"]["fixture_value_sha256"] == hashlib.sha256(secret_value.encode()).hexdigest()
    _assert_artifacts_redacted(admin, report, secret_value)
    _assert_postgres_ciphertext(project_id, secret_value)
    _assert_redis_clean(secret_value)
    assert secret_value not in admin.get(f"/api/v1/projects/{project_id}/audit").text

    delayed_version = _create_v2_case(admin, project_id, "inspect-delay", "api_token", url="/delay/3", method="GET")
    delayed_run = _submit_run(admin, project_id, env_id, delayed_version, f"inspect-{stamp}")
    task_ids = _wait_for_task_containers()
    for task_id in task_ids:
        inspected = json.dumps(subprocess.check_output(["docker", "inspect", task_id], text=True), ensure_ascii=False)
        assert secret_value not in inspected
    delayed_report = _wait_run(admin, delayed_run["id"])
    assert delayed_report["status"] == "passed", delayed_report

    missing_version = _create_v2_case(admin, project_id, "missing-variable", "missing_secret", url="/health", method="GET")
    missing_run = _submit_run(admin, project_id, env_id, missing_version, f"missing-{stamp}")
    missing_report = _wait_run(admin, missing_run["id"])
    assert missing_report["status"] == "infra_error"
    assert missing_report["attempts"][-1]["error_code"] == "configuration_error"

    v1_version = _create_v1_case(admin, project_id, "health")
    plan_version = _create_published_plan(admin, project_id, [v2_version, v1_version], "secret-plan")
    user_plan = admin.post(f"/api/v1/projects/{project_id}/plan-runs", json={"environment_id": env_id, "plan_version_id": plan_version, "idempotency_key": f"plan-user-{stamp}"})
    assert user_plan.status_code == 201, user_plan.text
    user_report = _wait_plan(admin, user_plan.json()["id"])
    assert user_report["status"] == "passed", user_report
    assert all(item["status"] == "passed" for item in user_report["items"])

    token_response = admin.post(f"/api/v1/projects/{project_id}/ci-tokens", json={"name": "n5-smoke-ci"})
    assert token_response.status_code == 201
    ci = httpx.Client(base_url=BASE, timeout=15, headers={"Authorization": f"Bearer {token_response.json()['token']}"})
    ci_plan = ci.post(f"/api/v1/ci/projects/{project_id}/plan-runs", json={"environment_id": env_id, "plan_version_id": plan_version, "idempotency_key": f"plan-ci-{stamp}"})
    assert ci_plan.status_code == 201, ci_plan.text
    ci_report = _wait_plan(ci, ci_plan.json()["id"], ci=True)
    assert ci_report["status"] == "passed", ci_report

    _compose("restart", "api")
    _wait_ready()
    assert admin.get(f"/api/v1/environments/{env_id}/secrets").status_code == 200
    _assert_no_task_containers()
    print({
        "variable_model": "pass",
        "secret_encryption": "pass",
        "secret_write_only": "pass",
        "v2_run": report["status"],
        "stdin_inspect": "pass",
        "missing_reference": missing_report["attempts"][-1]["error_code"],
        "user_plan": user_report["status"],
        "ci_plan": ci_report["status"],
        "artifacts": len(report["artifacts"]),
        "restart_persistence": "pass",
        "no_residual_task_containers": "pass",
        "project_id": project_id,
        "user_plan_run_id": user_plan.json()["id"],
        "ci_plan_run_id": ci_plan.json()["id"],
        "child_run_ids": [item["test_run_id"] for item in user_report["items"]],
    })


def _create_v2_case(client: httpx.Client, project_id: str, name: str, secret_name: str, *, url: str = "/echo", method: str = "POST") -> str:
    payload: dict[str, Any] = {"method": method, "url": url, "headers": {"x-fixture-token": f"{{{{secret.{secret_name}}}}}"}, "assertions": [{"type": "status_code", "expected": 200}]}
    if method == "POST":
        payload["body"] = {"value": f"{{{{secret.{secret_name}}}}}"}
    response = client.post(f"/api/v1/projects/{project_id}/test-cases", json={"name": name, "schema_version": "api-case-v2", "payload": payload})
    assert response.status_code == 201, response.text
    return response.json()["versions"][0]["id"]


def _create_v1_case(client: httpx.Client, project_id: str, name: str) -> str:
    response = client.post(f"/api/v1/projects/{project_id}/test-cases", json={"name": name, "payload": {"method": "GET", "url": "/health"}})
    assert response.status_code == 201, response.text
    return response.json()["versions"][0]["id"]


def _submit_run(client: httpx.Client, project_id: str, environment_id: str, version_id: str, key: str) -> dict[str, Any]:
    response = client.post(f"/api/v1/projects/{project_id}/runs", json={"environment_id": environment_id, "test_case_version_id": version_id, "idempotency_key": key})
    assert response.status_code == 201, response.text
    return response.json()


def _wait_run(client: httpx.Client, run_id: str, timeout_seconds: int = 90) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/runs/{run_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last.get("status") in TERMINAL:
            return last
        time.sleep(0.5)
    raise AssertionError(f"run did not reach terminal state: {last}")


def _create_published_plan(client: httpx.Client, project_id: str, version_ids: list[str], name: str) -> str:
    plan = client.post(f"/api/v1/projects/{project_id}/test-plans", json={"name": name})
    assert plan.status_code == 201, plan.text
    version = client.post(f"/api/v1/test-plans/{plan.json()['id']}/versions", json={})
    assert version.status_code == 201, version.text
    for ordinal, version_id in enumerate(version_ids, 1):
        item = client.post(f"/api/v1/test-plan-versions/{version.json()['id']}/items", json={"ordinal": ordinal, "test_case_version_id": version_id})
        assert item.status_code == 201, item.text
    published = client.post(f"/api/v1/test-plan-versions/{version.json()['id']}/publish")
    assert published.status_code == 200, published.text
    return published.json()["id"]


def _wait_plan(client: httpx.Client, plan_run_id: str, timeout_seconds: int = 120, *, ci: bool = False) -> dict[str, Any]:
    route = "/api/v1/ci/plan-runs" if ci else "/api/v1/plan-runs"
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"{route}/{plan_run_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last.get("status") in {"passed", "failed", "cancelled"}:
            return last
        time.sleep(0.5)
    raise AssertionError(f"plan did not reach terminal state: {last}")


def _assert_artifacts_redacted(client: httpx.Client, run: dict[str, Any], secret_value: str) -> None:
    for artifact in run["artifacts"]:
        content = client.get(f"/api/v1/artifacts/{artifact['id']}/download").content
        assert secret_value.encode() not in content


def _assert_postgres_ciphertext(project_id: str, secret_value: str) -> None:
    safe_project_id = str(UUID(project_id))
    query = f"SELECT es.ciphertext FROM environment_secrets es JOIN environments e ON e.id = es.environment_id WHERE e.project_id = '{safe_project_id}'"
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "postgres", "psql", "-At", "-U", "testops", "-d", "testops", "-c", query],
        check=True,
        capture_output=True,
        text=True,
    )
    values = [line for line in result.stdout.splitlines() if line]
    assert values and all(secret_value not in value for value in values)


def _assert_redis_clean(secret_value: str) -> None:
    for database in (0, 1):
        client = redis.Redis(host="localhost", port=6379, db=database)
        for key in client.scan_iter():
            raw = client.get(key) if client.type(key) == b"string" else b""
            dumped = client.dump(key) or b""
            assert secret_value.encode() not in raw and secret_value.encode() not in dumped


def _wait_for_task_containers(timeout_seconds: int = 30) -> list[str]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        result = subprocess.run(["docker", "ps", "-q", "--filter", "label=com.enterprise.testops.task=api-case-v2"], check=True, capture_output=True, text=True)
        ids = [item for item in result.stdout.splitlines() if item]
        if ids:
            return ids
        time.sleep(0.25)
    raise AssertionError("v2 task container was not observed")


def _assert_no_task_containers() -> None:
    result = subprocess.run(["docker", "ps", "-aq", "--filter", "label=com.enterprise.testops.task"], check=True, capture_output=True, text=True)
    assert not [item for item in result.stdout.splitlines() if item]


def _compose(*args: str) -> None:
    subprocess.run(["docker", "compose", *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


def _wait_ready(timeout_seconds: int = 60) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{BASE}/readyz", timeout=3).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise AssertionError("API did not return ready")


if __name__ == "__main__":
    main()
