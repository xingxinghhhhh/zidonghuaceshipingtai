from __future__ import annotations

import os
import subprocess
import time

import httpx

BASE = os.getenv("TESTOPS_API_BASE", "http://localhost:8000")
ADMIN_PASSWORD = os.environ["TESTOPS_ADMIN_PASSWORD"]
TERMINAL = {"passed", "failed", "cancelled"}


def main() -> None:
    admin = httpx.Client(base_url=BASE, timeout=10)
    assert admin.post("/api/v1/auth/login", json={"username": "n4-smoke-admin", "password": ADMIN_PASSWORD}).status_code == 200
    stamp = time.time_ns()
    project = admin.post("/api/v1/projects", json={"name": f"N4 Plan Smoke {stamp}"}).json()
    project_id = project["id"]
    environment = admin.post(f"/api/v1/projects/{project_id}/environments", json={"name": "fixture", "base_url": "http://fixture:8010"}).json()
    passed_a = _create_case(admin, project_id, "pass-a", {"method": "GET", "url": "/health"})
    passed_b = _create_case(admin, project_id, "pass-b", {"method": "GET", "url": "/status/200"})

    _plan, version = _create_published_plan(admin, project_id, [passed_a, passed_b], "passing-plan")
    immutable = admin.post(f"/api/v1/test-plan-versions/{version['id']}/items", json={"ordinal": 3, "test_case_version_id": passed_a})
    assert immutable.status_code == 409
    user_plan = _submit_user_plan(admin, project_id, environment["id"], version["id"], f"user-{stamp}")
    user_report = _wait_plan(admin, user_plan["id"])
    assert user_report["status"] == "passed", user_report
    assert [item["status"] for item in user_report["items"]] == ["passed", "passed"]
    child_ids = [item["test_run_id"] for item in user_report["items"]]
    assert len(set(child_ids)) == 2 and all(child_ids)
    child_created = [item["run"]["created_at"] for item in user_report["items"]]
    assert child_created == sorted(child_created), child_created
    assert all(len(item["run"]["artifacts"]) == 4 for item in user_report["items"])
    assert _wait_gate(admin, user_plan["id"], "passed", "passed")["passed"] == 2

    token_response = admin.post(f"/api/v1/projects/{project_id}/ci-tokens", json={"name": "n4-plan-ci"})
    assert token_response.status_code == 201, token_response.text
    ci_token = token_response.json()["token"]
    ci = httpx.Client(base_url=BASE, timeout=10, headers={"Authorization": f"Bearer {ci_token}"})
    ci_plan = ci.post(f"/api/v1/ci/projects/{project_id}/plan-runs", json={"environment_id": environment["id"], "plan_version_id": version["id"], "idempotency_key": f"ci-{stamp}", "source": "n4-compose", "ref": "main", "commit": "smoke"})
    assert ci_plan.status_code == 201, ci_plan.text
    ci_report = _wait_plan(ci, ci_plan.json()["id"], ci=True)
    assert ci_report["status"] == "passed", ci_report
    assert _wait_gate(ci, ci_plan.json()["id"], "passed", "passed", ci=True)["status"] == "passed"

    failed_version = _create_case(admin, project_id, "assertion-failure", {"method": "GET", "url": "/status/200", "assertions": [{"type": "status_code", "expected": 201}]})
    _assert_failed_plan(admin, project_id, environment["id"], [passed_a, failed_version], "assertion_failed", f"failed-{stamp}")
    timeout_version = _create_case(admin, project_id, "timeout", {"method": "GET", "url": "/delay/3", "timeout_seconds": 1})
    _assert_failed_plan(admin, project_id, environment["id"], [timeout_version], "timeout", f"timeout-{stamp}")
    unreachable = admin.post(f"/api/v1/projects/{project_id}/environments", json={"name": "unreachable", "base_url": "http://fixture:8999"}).json()
    _assert_failed_plan(admin, project_id, unreachable["id"], [passed_a], "infra_error", f"infra-{stamp}")

    _compose("stop", "minio")
    try:
        _assert_failed_plan(admin, project_id, environment["id"], [passed_a], "evidence_incomplete", f"evidence-{stamp}")
    finally:
        _compose("up", "-d", "minio")
        time.sleep(3)

    cancel_case = _create_case(admin, project_id, "cancel", {"method": "GET", "url": "/delay/10", "timeout_seconds": 10})
    _cancel_plan(admin, project_id, environment["id"], cancel_case, f"cancel-{stamp}")

    restart_plan = _submit_user_plan(admin, project_id, environment["id"], version["id"], f"restart-{stamp}")
    _wait_for_child(admin, restart_plan["id"])
    _compose("restart", "api")
    restart_report = _wait_plan(admin, restart_plan["id"])
    assert restart_report["status"] == "passed", restart_report

    assert not _task_container_ids()
    print({
        "plan_model": "pass",
        "immutable": "pass",
        "serial_children": 2,
        "user_gate": "passed",
        "ci_gate": "passed",
        "assertion_failed": "failed",
        "timeout": "failed",
        "environment": "failed",
        "evidence": "failed",
        "cancel": "cancelled",
        "restart_recovery": "passed",
        "artifacts_per_child": 4,
        "no_residual_task_containers": "pass",
    })


def _create_case(client: httpx.Client, project_id: str, name: str, payload: dict[str, object]) -> str:
    response = client.post(f"/api/v1/projects/{project_id}/test-cases", json={"name": name, "payload": payload})
    assert response.status_code == 201, response.text
    return response.json()["versions"][0]["id"]


def _create_published_plan(client: httpx.Client, project_id: str, version_ids: list[str], name: str) -> tuple[dict, dict]:
    plan = client.post(f"/api/v1/projects/{project_id}/test-plans", json={"name": name})
    assert plan.status_code == 201, plan.text
    version = client.post(f"/api/v1/test-plans/{plan.json()['id']}/versions", json={})
    assert version.status_code == 201, version.text
    version_body = version.json()
    for ordinal, version_id in enumerate(version_ids, 1):
        item = client.post(f"/api/v1/test-plan-versions/{version_body['id']}/items", json={"ordinal": ordinal, "test_case_version_id": version_id})
        assert item.status_code == 201, item.text
    published = client.post(f"/api/v1/test-plan-versions/{version_body['id']}/publish")
    assert published.status_code == 200, published.text
    return plan.json(), published.json()


def _submit_user_plan(client: httpx.Client, project_id: str, environment_id: str, version_id: str, key: str) -> dict:
    response = client.post(f"/api/v1/projects/{project_id}/plan-runs", json={"environment_id": environment_id, "plan_version_id": version_id, "idempotency_key": key})
    assert response.status_code == 201, response.text
    return response.json()


def _wait_plan(client: httpx.Client, plan_run_id: str, timeout_seconds: int = 120, ci: bool = False) -> dict:
    deadline = time.monotonic() + timeout_seconds
    last: dict = {}
    route = "/api/v1/ci/plan-runs" if ci else "/api/v1/plan-runs"
    while time.monotonic() < deadline:
        try:
            response = client.get(f"{route}/{plan_run_id}")
            if response.status_code == 200:
                last = response.json()
                if last.get("status") in TERMINAL:
                    return last
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise AssertionError(f"plan did not reach terminal state: {last}")


def _wait_gate(client: httpx.Client, plan_run_id: str, expected_status: str, expected_reason: str, ci: bool = False) -> dict:
    deadline = time.monotonic() + 120
    last: dict = {}
    route = "/api/v1/ci/plan-runs" if ci else "/api/v1/plan-runs"
    while time.monotonic() < deadline:
        response = client.get(f"{route}/{plan_run_id}/quality-gate")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] != "pending":
            assert last["status"] == expected_status and last["reason"] == expected_reason, last
            return last
        time.sleep(0.5)
    raise AssertionError(f"gate did not reach {expected_status}/{expected_reason}: {last}")


def _assert_failed_plan(client: httpx.Client, project_id: str, environment_id: str, version_ids: list[str], reason: str, key: str) -> None:
    _plan, version = _create_published_plan(client, project_id, version_ids, key)
    submitted = _submit_user_plan(client, project_id, environment_id, version["id"], key)
    report = _wait_plan(client, submitted["id"])
    assert report["status"] == "failed", report
    _wait_gate(client, submitted["id"], "failed", reason)


def _wait_for_child(client: httpx.Client, plan_run_id: str) -> dict:
    deadline = time.monotonic() + 30
    last: dict = {}
    while time.monotonic() < deadline:
        last = client.get(f"/api/v1/plan-runs/{plan_run_id}").json()
        if last["items"] and last["items"][0]["test_run_id"]:
            return last
        time.sleep(0.5)
    raise AssertionError(f"plan did not create child: {last}")


def _cancel_plan(client: httpx.Client, project_id: str, environment_id: str, version_id: str, key: str) -> None:
    plan = _create_published_plan(client, project_id, [version_id, version_id], "cancel-plan")[1]
    submitted = _submit_user_plan(client, project_id, environment_id, plan["id"], key)
    _wait_for_child(client, submitted["id"])
    cancelled = client.post(f"/api/v1/plan-runs/{submitted['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    report = _wait_plan(client, submitted["id"])
    assert report["status"] == "cancelled", report
    assert report["items"][0]["status"] == "cancelled", report
    assert report["items"][1]["test_run_id"] is None and report["items"][1]["status"] == "cancelled", report


def _compose(*args: str) -> None:
    subprocess.run(["docker", "compose", *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)


def _task_container_ids() -> list[str]:
    result = subprocess.run(["docker", "ps", "-aq", "--filter", "label=com.enterprise.testops.task"], check=True, capture_output=True, text=True)
    return [item for item in result.stdout.splitlines() if item]


if __name__ == "__main__":
    main()
