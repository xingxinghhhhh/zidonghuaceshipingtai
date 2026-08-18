from __future__ import annotations

import os
import time

import httpx

BASE = os.getenv("TESTOPS_API_BASE", "http://localhost:8000")
ADMIN_PASSWORD = os.environ["TESTOPS_ADMIN_PASSWORD"]


def main() -> None:
    admin = httpx.Client(base_url=BASE, timeout=10)
    assert admin.post("/api/v1/auth/login", json={"username": "n3-smoke-admin", "password": ADMIN_PASSWORD}).status_code == 200
    stamp = time.time_ns()
    project = admin.post("/api/v1/projects", json={"name": f"N3 CI Smoke {stamp}"}).json()
    environment = admin.post(f"/api/v1/projects/{project['id']}/environments", json={"name": "fixture", "base_url": "http://fixture:8010"}).json()
    case = admin.post(f"/api/v1/projects/{project['id']}/test-cases", json={"name": "health", "payload": {"method": "GET", "url": "/health", "assertions": [{"type": "status_code", "expected": 200}]}}).json()
    token_response = admin.post(f"/api/v1/projects/{project['id']}/ci-tokens", json={"name": "compose-smoke"})
    assert token_response.status_code == 201, token_response.text
    raw_token = token_response.json()["token"]
    assert raw_token not in admin.get(f"/api/v1/projects/{project['id']}/ci-tokens").text
    ci = httpx.Client(base_url=BASE, timeout=10, headers={"Authorization": f"Bearer {raw_token}"})
    payload = {"environment_id": environment["id"], "test_case_version_id": case["versions"][0]["id"], "idempotency_key": f"n3-ci-{stamp}", "source": "compose-smoke", "ref": "main", "commit": "smoke"}
    first = ci.post(f"/api/v1/ci/projects/{project['id']}/runs", json=payload)
    second = ci.post(f"/api/v1/ci/projects/{project['id']}/runs", json=payload)
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    run_id = first.json()["id"]
    gate = {"status": "pending"}
    for _ in range(60):
        gate_response = ci.get(f"/api/v1/ci/runs/{run_id}/quality-gate")
        assert gate_response.status_code == 200, gate_response.text
        gate = gate_response.json()
        if gate["status"] != "pending":
            break
        time.sleep(0.5)
    assert gate == {"run_id": run_id, "run_status": "passed", "status": "passed", "reason": "passed"}, gate
    assert ci.get(f"/api/v1/ci/runs/{run_id}").json()["source"] == "compose-smoke"
    audit = admin.get(f"/api/v1/projects/{project['id']}/audit").text
    assert raw_token not in audit
    token_id = admin.get(f"/api/v1/projects/{project['id']}/ci-tokens").json()[0]["id"]
    assert admin.post(f"/api/v1/projects/{project['id']}/ci-tokens/{token_id}/revoke").status_code == 200
    assert ci.get(f"/api/v1/ci/runs/{run_id}").status_code == 401
    print({"ci_token": "pass", "idempotency": "pass", "quality_gate": gate["status"], "revocation": "pass", "secret_redaction": "pass"})


if __name__ == "__main__":
    main()
