from __future__ import annotations

import os
import subprocess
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
    gate = _wait_for_gate(ci, run_id, "passed", "passed")
    assert ci.get(f"/api/v1/ci/runs/{run_id}").json()["source"] == "compose-smoke"

    failed_version = _create_case(admin, project["id"], "assertion-failure", {"method": "GET", "url": "/status/200", "assertions": [{"type": "status_code", "expected": 201}]})
    failed_run = _submit(ci, project["id"], environment["id"], failed_version, f"n3-ci-failed-{stamp}")
    failed_gate = _wait_for_gate(ci, failed_run["id"], "failed", "assertion_failed")

    timeout_version = _create_case(admin, project["id"], "request-timeout", {"method": "GET", "url": "/delay/3", "timeout_seconds": 1})
    timeout_run = _submit(ci, project["id"], environment["id"], timeout_version, f"n3-ci-timeout-{stamp}", timeout_seconds=1)
    timeout_gate = _wait_for_gate(ci, timeout_run["id"], "failed", "timeout")

    unreachable_environment = admin.post(f"/api/v1/projects/{project['id']}/environments", json={"name": "unreachable", "base_url": "http://fixture:8999"}).json()
    unreachable_run = _submit(ci, project["id"], unreachable_environment["id"], case["versions"][0]["id"], f"n3-ci-unreachable-{stamp}")
    unreachable_gate = _wait_for_gate(ci, unreachable_run["id"], "failed", "infra_error")

    worker_lost_version = _create_case(admin, project["id"], "worker-lost", {"method": "GET", "url": "/delay/10", "timeout_seconds": 10})
    worker_lost_run = _submit(ci, project["id"], environment["id"], worker_lost_version, f"n3-ci-worker-lost-{stamp}", timeout_seconds=10)
    _wait_for_run_status(ci, worker_lost_run["id"], {"leased", "running"})
    _compose("stop", "worker")
    try:
        _compose("up", "-d", "worker")
        worker_lost_gate = _wait_for_gate(ci, worker_lost_run["id"], "failed", "infra_error", timeout_seconds=90)
        worker_lost_run_result = ci.get(f"/api/v1/ci/runs/{worker_lost_run['id']}").json()
        assert worker_lost_run_result["status"] == "infra_error"
        assert worker_lost_run_result["attempts"][-1]["error_code"] == "worker_lost", worker_lost_run_result
    finally:
        _compose("up", "-d", "worker")
        _cleanup_task_containers()

    evidence_version = _create_case(admin, project["id"], "evidence-incomplete", {"method": "GET", "url": "/health", "assertions": [{"type": "status_code", "expected": 200}]})
    _compose("stop", "minio")
    try:
        evidence_run = _submit(ci, project["id"], environment["id"], evidence_version, f"n3-ci-evidence-{stamp}")
        evidence_gate = _wait_for_gate(ci, evidence_run["id"], "failed", "evidence_incomplete", timeout_seconds=60)
    finally:
        _compose("up", "-d", "minio")
        time.sleep(3)

    audit = admin.get(f"/api/v1/projects/{project['id']}/audit").text
    assert raw_token not in audit
    token_id = admin.get(f"/api/v1/projects/{project['id']}/ci-tokens").json()[0]["id"]
    assert admin.post(f"/api/v1/projects/{project['id']}/ci-tokens/{token_id}/revoke").status_code == 200
    assert ci.get(f"/api/v1/ci/runs/{run_id}").status_code == 401
    _assert_no_task_containers()
    print({"ci_token": "pass", "passed": gate["status"], "assertion_failed": failed_gate["reason"], "timeout": timeout_gate["reason"], "environment": unreachable_gate["reason"], "worker_lost": "attempt.worker_lost", "worker_lost_gate": worker_lost_gate["reason"], "evidence": evidence_gate["reason"], "idempotency": "pass", "revocation": "pass", "secret_redaction": "pass"})


def _create_case(admin: httpx.Client, project_id: str, name: str, payload: dict[str, object]) -> str:
    response = admin.post(f"/api/v1/projects/{project_id}/test-cases", json={"name": name, "payload": payload})
    assert response.status_code == 201, response.text
    return response.json()["versions"][0]["id"]


def _submit(ci: httpx.Client, project_id: str, environment_id: str, version_id: str, key: str, timeout_seconds: int = 30) -> dict[str, object]:
    response = ci.post(f"/api/v1/ci/projects/{project_id}/runs", json={"environment_id": environment_id, "test_case_version_id": version_id, "idempotency_key": key, "timeout_seconds": timeout_seconds})
    assert response.status_code == 201, response.text
    return response.json()


def _wait_for_run_status(ci: httpx.Client, run_id: str, statuses: set[str], timeout_seconds: int = 30) -> dict[str, object]:
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, object] = {}
    while time.monotonic() < deadline:
        response = ci.get(f"/api/v1/ci/runs/{run_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in statuses:
            return last
        time.sleep(0.5)
    raise AssertionError(f"run did not reach {statuses}: {last}")


def _wait_for_gate(ci: httpx.Client, run_id: str, expected_status: str, expected_reason: str, timeout_seconds: int = 60) -> dict[str, str]:
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, str] = {}
    while time.monotonic() < deadline:
        response = ci.get(f"/api/v1/ci/runs/{run_id}/quality-gate")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] != "pending":
            assert last == {"run_id": run_id, "run_status": "passed" if expected_status == "passed" else last["run_status"], "status": expected_status, "reason": expected_reason}, last
            return last
        time.sleep(0.5)
    raise AssertionError(f"gate did not reach {expected_status}/{expected_reason}: {last}")


def _compose(*args: str) -> None:
    subprocess.run(["docker", "compose", *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


def _task_container_ids() -> list[str]:
    result = subprocess.run(["docker", "ps", "-aq", "--filter", "label=com.enterprise.testops.task"], check=True, capture_output=True, text=True)
    return [item for item in result.stdout.splitlines() if item]


def _cleanup_task_containers() -> None:
    ids = _task_container_ids()
    if ids:
        subprocess.run(["docker", "rm", "-f", *ids], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


def _assert_no_task_containers() -> None:
    assert not _task_container_ids()


if __name__ == "__main__":
    main()
