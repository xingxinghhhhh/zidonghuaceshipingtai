"""Exercise the public API through the isolated task-runtime boundary."""

from __future__ import annotations

import os
import subprocess
import time
from uuid import uuid4

import httpx

BASE = os.getenv("TESTOPS_API_BASE", "http://localhost:8000")


def wait_run(client: httpx.Client, run_id: str) -> dict[str, object]:
    for _ in range(60):
        result = client.get(f"/api/v1/runs/{run_id}").json()
        if result.get("status") in {"passed", "failed", "timeout", "cancelled", "infra_error", "evidence_incomplete"}:
            return result
        time.sleep(0.5)
    raise AssertionError("run did not converge")


def main() -> None:
    username = os.environ["TESTOPS_ADMIN_USERNAME"]
    password = os.environ["TESTOPS_ADMIN_PASSWORD"]
    secret = "synthetic-runtime-secret-" + uuid4().hex
    with httpx.Client(base_url=BASE, timeout=20) as client:
        assert client.post("/api/v1/auth/login", json={"username": username, "password": password}).status_code == 200
        project = client.post("/api/v1/projects", json={"name": "Runtime boundary smoke"}).json()
        project_id = project["id"]
        environment = client.post(
            f"/api/v1/projects/{project_id}/environments",
            json={"name": "fixture", "base_url": "http://fixture:8010"},
        ).json()
        environment_id = environment["id"]
        assert client.put(f"/api/v1/environments/{environment_id}/secrets/api_token", json={"value": secret}).status_code == 200

        v1 = client.post(
            f"/api/v1/projects/{project_id}/test-cases",
            json={"name": "v1-health", "payload": {"method": "GET", "url": "/health", "assertions": [{"type": "status_code", "expected": 200}]}},
        ).json()
        passed = client.post(
            f"/api/v1/projects/{project_id}/runs",
            json={"environment_id": environment_id, "test_case_version_id": v1["versions"][0]["id"], "idempotency_key": "runtime-v1"},
        ).json()
        passed = wait_run(client, passed["id"])
        assert passed["status"] == "passed", passed

        v2 = client.post(
            f"/api/v1/projects/{project_id}/test-cases",
            json={
                "name": "v2-secret-stdin",
                "schema_version": "api-case-v2",
                "payload": {"method": "POST", "url": "/echo", "headers": {"x-fixture-token": "{{secret.api_token}}"}, "body": {"value": "{{secret.api_token}}"}, "assertions": [{"type": "status_code", "expected": 200}]},
            },
        ).json()
        secret_run = client.post(
            f"/api/v1/projects/{project_id}/runs",
            json={"environment_id": environment_id, "test_case_version_id": v2["versions"][0]["id"], "idempotency_key": "runtime-v2"},
        ).json()
        secret_run = wait_run(client, secret_run["id"])
        assert secret_run["status"] == "passed", secret_run
        artifacts = client.get(f"/api/v1/runs/{secret_run['id']}/artifacts").json()
        assert {item["kind"] for item in artifacts} == {"result.json", "request-response.json", "junit.xml", "execution.log"}
        for artifact in artifacts:
            content = client.get(f"/api/v1/artifacts/{artifact['id']}/download").content
            assert secret.encode() not in content

        timeout_case = client.post(
            f"/api/v1/projects/{project_id}/test-cases",
            json={"name": "timeout", "payload": {"method": "GET", "url": "/delay/2", "timeout_seconds": 1}},
        ).json()
        timeout_run = client.post(
            f"/api/v1/projects/{project_id}/runs",
            json={"environment_id": environment_id, "test_case_version_id": timeout_case["versions"][0]["id"], "idempotency_key": "runtime-timeout", "timeout_seconds": 1},
        ).json()
        timeout_run = wait_run(client, timeout_run["id"])
        assert timeout_run["status"] == "timeout" and timeout_run["attempts"][0]["error_code"] == "request_timeout", timeout_run

    residual = subprocess.run(["docker", "ps", "-aq", "--filter", "label=com.enterprise.testops.runtime=task-runtime-v1"], capture_output=True, text=True, check=True).stdout.strip()
    assert not residual, f"runtime task containers remain: {residual}"
    print({"status": "passed", "v1": "pass", "v2_secret_stdin": "pass", "timeout": "pass", "artifact_redaction": "pass", "cleanup": "pass"})


if __name__ == "__main__":
    main()
