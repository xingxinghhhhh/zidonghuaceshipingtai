from fastapi.testclient import TestClient

from backend.app.auth import hash_password
from backend.app.db import Base, SessionLocal, engine
from backend.app.main import app
from backend.app.models import User


def setup_function() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def _project_case(client: TestClient, name: str = "plan-project") -> tuple[dict, dict, dict]:
    project = client.post("/api/v1/projects", json={"name": name}, headers={"x-actor": "alice"}).json()
    environment = client.post(
        f"/api/v1/projects/{project['id']}/environments",
        json={"name": "fixture", "base_url": "http://127.0.0.1:8010"},
        headers={"x-actor": "alice"},
    ).json()
    first = client.post(
        f"/api/v1/projects/{project['id']}/test-cases",
        json={"name": "health", "payload": {"method": "GET", "url": "/health"}},
        headers={"x-actor": "alice"},
    ).json()
    return project, environment, first


def _published_plan(client: TestClient, project: dict, version_ids: list[str], name: str = "smoke") -> tuple[dict, dict]:
    plan = client.post(f"/api/v1/projects/{project['id']}/test-plans", json={"name": name}, headers={"x-actor": "alice"}).json()
    version = client.post(f"/api/v1/test-plans/{plan['id']}/versions", json={}, headers={"x-actor": "alice"}).json()
    for ordinal, version_id in enumerate(version_ids, start=1):
        response = client.post(
            f"/api/v1/test-plan-versions/{version['id']}/items",
            json={"ordinal": ordinal, "test_case_version_id": version_id},
            headers={"x-actor": "alice"},
        )
        assert response.status_code == 201
    published = client.post(f"/api/v1/test-plan-versions/{version['id']}/publish", headers={"x-actor": "alice"})
    assert published.status_code == 200
    return plan, published.json()


def test_plan_version_is_immutable_and_child_runs_are_serial_and_complete() -> None:
    client = TestClient(app)
    project, environment, first_case = _project_case(client)
    second_case = client.post(
        f"/api/v1/projects/{project['id']}/test-cases",
        json={"name": "health-2", "payload": {"method": "GET", "url": "/health"}},
        headers={"x-actor": "alice"},
    ).json()
    plan, version = _published_plan(client, project, [first_case["versions"][0]["id"], second_case["versions"][0]["id"]])
    assert version["status"] == "published"
    assert version["content_hash"]
    assert client.post(
        f"/api/v1/test-plan-versions/{version['id']}/items",
        json={"ordinal": 3, "test_case_version_id": first_case["versions"][0]["id"]},
        headers={"x-actor": "alice"},
    ).status_code == 409

    submitted = client.post(
        f"/api/v1/projects/{project['id']}/plan-runs",
        json={"environment_id": environment["id"], "plan_version_id": version["id"], "idempotency_key": "plan-pass"},
        headers={"x-actor": "alice"},
    )
    assert submitted.status_code == 201
    plan_run_id = submitted.json()["id"]
    duplicate = client.post(
        f"/api/v1/projects/{project['id']}/plan-runs",
        json={"environment_id": environment["id"], "plan_version_id": version["id"], "idempotency_key": "plan-pass"},
        headers={"x-actor": "alice"},
    )
    assert duplicate.status_code == 201 and duplicate.json()["id"] == plan_run_id
    report = client.get(f"/api/v1/plan-runs/{plan_run_id}", headers={"x-actor": "alice"})
    assert report.status_code == 200
    body = report.json()
    assert body["status"] == "passed"
    assert [item["ordinal"] for item in body["items"]] == [1, 2]
    assert all(item["status"] == "passed" for item in body["items"])
    assert len({item["test_run_id"] for item in body["items"]}) == 2
    assert all(len(item["run"]["artifacts"]) == 4 for item in body["items"])
    gate = client.get(f"/api/v1/plan-runs/{plan_run_id}/quality-gate", headers={"x-actor": "alice"}).json()
    assert gate["status"] == "passed" and gate["reason"] == "passed"
    assert gate["passed"] == 2

    different = client.post(
        f"/api/v1/projects/{project['id']}/plan-runs",
        json={"environment_id": environment["id"], "plan_version_id": version["id"], "idempotency_key": "plan-pass"},
        headers={"x-actor": "alice"},
    )
    assert different.status_code == 201
    assert different.json()["id"] == plan_run_id
    assert client.get(f"/api/v1/test-plans/{plan['id']}", headers={"x-actor": "alice"}).json()["versions"][0]["id"] == version["id"]


def test_plan_fail_closed_ci_trigger_and_project_isolation() -> None:
    client = TestClient(app)
    project, environment, first_case = _project_case(client, "plan-a")
    failing_case = client.post(
        f"/api/v1/projects/{project['id']}/test-cases",
        json={
            "name": "expected-failure",
            "payload": {"method": "GET", "url": "/health", "assertions": [{"type": "status_code", "expected": 201}]},
        },
        headers={"x-actor": "alice"},
    ).json()
    _plan, version = _published_plan(client, project, [first_case["versions"][0]["id"], failing_case["versions"][0]["id"]], "failure-plan")
    failed_run = client.post(
        f"/api/v1/projects/{project['id']}/plan-runs",
        json={"environment_id": environment["id"], "plan_version_id": version["id"], "idempotency_key": "plan-fail"},
        headers={"x-actor": "alice"},
    ).json()
    failed_report = client.get(f"/api/v1/plan-runs/{failed_run['id']}", headers={"x-actor": "alice"}).json()
    assert failed_report["status"] == "failed"
    failure_gate = client.get(f"/api/v1/plan-runs/{failed_run['id']}/quality-gate", headers={"x-actor": "alice"}).json()
    assert failure_gate["status"] == "failed"
    assert failure_gate["reason"] == "assertion_failed"
    assert failure_gate["failures"][0]["status"] == "failed"

    token_response = client.post(f"/api/v1/projects/{project['id']}/ci-tokens", json={"name": "plan-ci"}, headers={"x-actor": "alice"})
    assert token_response.status_code == 201
    ci_headers = {"Authorization": f"Bearer {token_response.json()['token']}"}
    ci_run = client.post(
        f"/api/v1/ci/projects/{project['id']}/plan-runs",
        json={"environment_id": environment["id"], "plan_version_id": version["id"], "idempotency_key": "ci-plan"},
        headers=ci_headers,
    )
    assert ci_run.status_code == 201
    ci_gate = client.get(f"/api/v1/ci/plan-runs/{ci_run.json()['id']}/quality-gate", headers=ci_headers)
    assert ci_gate.status_code == 200 and ci_gate.json()["status"] == "failed"

    other_project, other_environment, other_case = _project_case(client, "plan-b")
    other_plan, _other_version = _published_plan(client, other_project, [other_case["versions"][0]["id"]], "other-plan")
    assert client.post(
        f"/api/v1/test-plan-versions/{version['id']}/items",
        json={"ordinal": 9, "test_case_version_id": other_case["versions"][0]["id"]},
        headers={"x-actor": "alice"},
    ).status_code == 409
    assert client.post(
        f"/api/v1/projects/{project['id']}/plan-runs",
        json={"environment_id": other_environment["id"], "plan_version_id": version["id"], "idempotency_key": "cross-env"},
        headers={"x-actor": "alice"},
    ).status_code == 403
    assert client.get(f"/api/v1/test-plans/{other_plan['id']}", headers={"x-actor": "alice"}).status_code == 200


def test_viewer_can_read_but_cannot_edit_or_execute_plan() -> None:
    client = TestClient(app)
    project, _environment, first_case = _project_case(client)
    db = SessionLocal()
    db.add(User(username="viewer-plan", password_hash=hash_password("viewer-plan-password"), active=True))
    db.commit()
    db.close()
    assert client.post(f"/api/v1/projects/{project['id']}/members", json={"username": "viewer-plan", "role": "viewer"}, headers={"x-actor": "alice"}).status_code == 200
    _plan, version = _published_plan(client, project, [first_case["versions"][0]["id"]])
    viewer = TestClient(app)
    assert viewer.post("/api/v1/auth/login", json={"username": "viewer-plan", "password": "viewer-plan-password"}).status_code == 200
    assert viewer.get(f"/api/v1/test-plans/{_plan['id']}").status_code == 200
    assert viewer.post(f"/api/v1/test-plans/{_plan['id']}/versions", json={}).status_code == 403
    assert viewer.post(
        f"/api/v1/projects/{project['id']}/plan-runs",
        json={"environment_id": "missing", "plan_version_id": version["id"], "idempotency_key": "viewer-plan"},
    ).status_code == 403
