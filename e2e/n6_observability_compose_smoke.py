"""N6 evidence smoke: secret leak scan, diagnostics RBAC, and Prometheus rules."""

from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Any

import httpx

BASE = os.getenv("TESTOPS_API_BASE", "http://localhost:8000")
PROM_BASE = os.getenv("TESTOPS_PROM_BASE", "http://localhost:9090")
ADMIN_PASSWORD = os.environ["TESTOPS_ADMIN_PASSWORD"]
TERMINAL = {"passed", "failed", "timeout", "cancelled", "infra_error", "evidence_incomplete"}


def main() -> None:
    stamp = time.time_ns()
    admin = _login("n6-smoke-admin", ADMIN_PASSWORD)
    project_a = _create_project(admin, f"N6 observability A {stamp}")
    project_b = _create_project(admin, f"N6 observability B {stamp}")
    env_a = _create_environment(admin, project_a["id"])
    env_b = _create_environment(admin, project_b["id"])

    secret = f"n6-dynamic-secret-{stamp}"
    secret_response = admin.put(f"/api/v1/environments/{env_a['id']}/secrets/api_token", json={"value": secret})
    assert secret_response.status_code == 200 and secret not in secret_response.text
    version_a = _create_v2_case(admin, project_a["id"])
    version_b = _create_v1_case(admin, project_b["id"])
    run_a = _submit_run(admin, project_a["id"], env_a["id"], version_a, f"n6-a-{stamp}")
    run_b = _submit_run(admin, project_b["id"], env_b["id"], version_b, f"n6-b-{stamp}")
    report_a = _wait_run(admin, run_a["id"])
    report_b = _wait_run(admin, run_b["id"])
    assert report_a["status"] == "passed", report_a
    assert report_b["status"] == "passed", report_b
    assert len(report_a["artifacts"]) == 4

    diagnostics = [
        admin.get(f"/api/v1/projects/{project_a['id']}/diagnostics/summary"),
        admin.get(f"/api/v1/projects/{project_a['id']}/diagnostics/failures"),
        admin.get(f"/api/v1/runs/{run_a['id']}/diagnostics"),
    ]
    assert all(response.status_code == 200 for response in diagnostics)

    users = {}
    for role in ("project_admin", "tester", "viewer"):
        username = f"n6-{role.replace('_', '-')}-{stamp}"
        password = f"N6-{role}-{stamp}-Safe!"
        created = admin.post("/api/v1/platform/users", json={"username": username, "password": password})
        assert created.status_code == 201, created.text
        member = admin.post(f"/api/v1/projects/{project_a['id']}/members", json={"username": username, "role": role})
        assert member.status_code == 200, member.text
        users[role] = _login(username, password)

    assert users["project_admin"].get(f"/api/v1/projects/{project_a['id']}/diagnostics/summary").status_code == 200
    assert users["project_admin"].get(f"/api/v1/projects/{project_b['id']}/diagnostics/summary").status_code == 403
    assert users["project_admin"].get(f"/api/v1/projects/{project_a['id']}/diagnostics/failures").status_code == 200
    assert users["project_admin"].get(f"/api/v1/runs/{run_a['id']}/diagnostics").status_code == 200
    assert users["project_admin"].get(f"/api/v1/runs/{run_b['id']}/diagnostics").status_code == 404
    assert users["project_admin"].get("/api/v1/runs/not-a-real-run/diagnostics").status_code == 404
    for role in ("tester", "viewer"):
        assert users[role].get(f"/api/v1/projects/{project_a['id']}/diagnostics/summary").status_code == 403
        assert users[role].get(f"/api/v1/projects/{project_a['id']}/diagnostics/failures").status_code == 403
        assert users[role].get(f"/api/v1/runs/{run_a['id']}/diagnostics").status_code == 403
    assert admin.get(f"/api/v1/projects/{project_b['id']}/diagnostics/summary").status_code == 200

    metrics = admin.get("/metrics")
    rules = httpx.get(f"{PROM_BASE}/api/v1/rules", timeout=10)
    query = httpx.get(f"{PROM_BASE}/api/v1/query", params={"query": "testops_runs_total"}, timeout=10)
    assert metrics.status_code == 200 and rules.status_code == 200 and query.status_code == 200
    rules_body = rules.json()
    groups = {group["name"] for group in rules_body["data"]["groups"]}
    assert "testops-local-baseline" in groups, rules.text
    assert query.json()["status"] == "success"

    artifact_bodies = [admin.get(f"/api/v1/artifacts/{artifact['id']}/download").content for artifact in report_a["artifacts"]]
    logs = subprocess.run(["docker", "compose", "logs", "--no-color", "api", "worker"], check=True, capture_output=True, text=True).stdout
    prom_text = metrics.text + rules.text + query.text
    diagnostic_text = "".join(response.text for response in diagnostics)
    scanned = "\n".join([logs, prom_text, diagnostic_text, *(body.decode("utf-8", "replace") for body in artifact_bodies)])
    assert secret not in scanned

    # The N6 patch must not alter any task transport or v1/v2 execution contract.
    changed = subprocess.run(["git", "diff", "--name-only", "a61ca7f", "HEAD"], check=True, capture_output=True, text=True).stdout.splitlines()
    forbidden = {"worker/app/container_runtime.py", "worker/app/task_runner.py", "backend/app/redaction.py"}
    assert not forbidden.intersection(changed), changed
    print({
        "secret_leak_scan": "pass", "diagnostics_admin": "pass", "diagnostics_tester_viewer": "pass",
        "diagnostics_cross_project": "pass", "run_existence_hidden": "pass", "prometheus_rules_loaded": "pass",
        "prometheus_query": "success", "artifacts_scanned": len(artifact_bodies), "protocol_files_unchanged": "pass",
        "project_a": project_a["id"], "run_a": run_a["id"],
    })


def _login(username: str, password: str) -> httpx.Client:
    client = httpx.Client(base_url=BASE, timeout=15)
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return client


def _create_project(client: httpx.Client, name: str) -> dict[str, Any]:
    response = client.post("/api/v1/projects", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def _create_environment(client: httpx.Client, project_id: str) -> dict[str, Any]:
    response = client.post(f"/api/v1/projects/{project_id}/environments", json={"name": "fixture", "base_url": "http://fixture:8010"})
    assert response.status_code == 201, response.text
    return response.json()


def _create_v2_case(client: httpx.Client, project_id: str) -> str:
    payload = {"method": "POST", "url": "/echo", "headers": {"x-fixture-token": "{{secret.api_token}}"}, "body": {"value": "{{secret.api_token}}"}, "assertions": [{"type": "status_code", "expected": 200}]}
    response = client.post(f"/api/v1/projects/{project_id}/test-cases", json={"name": "dynamic-secret", "schema_version": "api-case-v2", "payload": payload})
    assert response.status_code == 201, response.text
    return response.json()["versions"][0]["id"]


def _create_v1_case(client: httpx.Client, project_id: str) -> str:
    response = client.post(f"/api/v1/projects/{project_id}/test-cases", json={"name": "health", "payload": {"method": "GET", "url": "/health"}})
    assert response.status_code == 201, response.text
    return response.json()["versions"][0]["id"]


def _submit_run(client: httpx.Client, project_id: str, environment_id: str, version_id: str, key: str) -> dict[str, Any]:
    response = client.post(f"/api/v1/projects/{project_id}/runs", json={"environment_id": environment_id, "test_case_version_id": version_id, "idempotency_key": key})
    assert response.status_code == 201, response.text
    return response.json()


def _wait_run(client: httpx.Client, run_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 120
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/runs/{run_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last.get("status") in TERMINAL:
            return last
        time.sleep(0.5)
    raise AssertionError(f"run did not reach terminal state: {json.dumps(last)}")


if __name__ == "__main__":
    main()
