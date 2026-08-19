from __future__ import annotations

import os
import time

import httpx

BASE = os.getenv("TESTOPS_API_BASE", "http://localhost:8000")
ADMIN_PASSWORD = os.environ["TESTOPS_ADMIN_PASSWORD"]
ADMIN_USERNAME = os.getenv("TESTOPS_ADMIN_USERNAME", "admin")
VIEWER_PASSWORD = "n2-viewer-password-123"


def main() -> None:
    admin = httpx.Client(base_url=BASE, timeout=10)
    assert admin.post("/api/v1/auth/login", json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD}).status_code == 200
    assert admin.get("/api/v1/auth/me").status_code == 200
    user_response = admin.post("/api/v1/platform/users", json={"username": "n2-viewer", "password": VIEWER_PASSWORD})
    assert user_response.status_code in {201, 409}, user_response.text

    project = admin.post("/api/v1/projects", json={"name": "N2 Compose RBAC"}).json()
    environment = admin.post(f"/api/v1/projects/{project['id']}/environments", json={"name": "fixture", "base_url": "http://fixture:8010"}).json()
    case = admin.post(f"/api/v1/projects/{project['id']}/test-cases", json={"name": "health", "payload": {"method": "GET", "url": "/health", "assertions": [{"type": "status_code", "expected": 200}]}}).json()
    run = admin.post(f"/api/v1/projects/{project['id']}/runs", json={"environment_id": environment["id"], "test_case_version_id": case["versions"][0]["id"], "idempotency_key": f"n2-compose-{time.time_ns()}"}).json()
    for _ in range(40):
        run = admin.get(f"/api/v1/runs/{run['id']}").json()
        if run["status"] in {"passed", "failed", "timeout", "cancelled", "infra_error", "evidence_incomplete"}:
            break
        time.sleep(0.5)
    assert run["status"] == "passed", run
    assert len(admin.get(f"/api/v1/runs/{run['id']}/artifacts").json()) == 4

    viewer = httpx.Client(base_url=BASE, timeout=10)
    assert viewer.post("/api/v1/auth/login", json={"username": "n2-viewer", "password": VIEWER_PASSWORD}).status_code == 200
    assert viewer.get(f"/api/v1/projects/{project['id']}").status_code == 403
    assert admin.post(f"/api/v1/projects/{project['id']}/members", json={"username": "n2-viewer", "role": "viewer"}).status_code == 200
    assert viewer.get(f"/api/v1/projects/{project['id']}").status_code == 200
    assert viewer.post(f"/api/v1/projects/{project['id']}/test-cases", json={"name": "blocked", "payload": {"method": "GET", "url": "/health"}}).status_code == 403
    assert viewer.post("/api/v1/auth/logout").status_code == 200
    assert viewer.get("/api/v1/auth/me").status_code == 401
    print({"login": "pass", "run": run["status"], "artifacts": 4, "viewer_isolation": "pass", "viewer_logout": "pass"})


if __name__ == "__main__":
    main()
