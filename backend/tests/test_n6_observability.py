from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.observability import METRIC_CONTRACT, _redact


def test_metrics_contract_and_request_id_are_stable() -> None:
    response = TestClient(app).get("/metrics", headers={"X-Request-ID": "n6-test-1"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "n6-test-1"
    body = response.text
    assert 'route="/metrics"' not in body  # metrics endpoint is intentionally not self-counted
    assert "testops_queue_depth" in body
    assert METRIC_CONTRACT["testops_api_requests_total"] == ("method", "route", "status")


def test_invalid_request_id_is_replaced() -> None:
    response = TestClient(app).get("/healthz", headers={"X-Request-ID": "bad id with spaces"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] != "bad id with spaces"


def test_log_redaction_does_not_emit_credentials() -> None:
    redacted = _redact({"password": "plain", "authorization": "Bearer abc", "run_id": "run-1"})
    assert redacted == {"password": "[REDACTED]", "authorization": "[REDACTED]", "run_id": "run-1"}


def test_project_diagnostics_are_project_admin_only() -> None:
    client = TestClient(app)
    project = client.post("/api/v1/projects", json={"name": "N6 diagnostics"}, headers={"x-actor": "alice"}).json()
    summary = client.get(f"/api/v1/projects/{project['id']}/diagnostics/summary", headers={"x-actor": "alice"})
    assert summary.status_code == 200
    assert summary.json()["project_id"] == project["id"]
    assert client.get(f"/api/v1/projects/{project['id']}/diagnostics/failures", headers={"x-actor": "bob"}).status_code == 403


def test_cross_project_run_diagnostics_hide_run_existence() -> None:
    client = TestClient(app)
    first = client.post("/api/v1/projects", json={"name": "N6 run A"}, headers={"x-actor": "alice"}).json()
    second = client.post("/api/v1/projects", json={"name": "N6 run B"}, headers={"x-actor": "alice"}).json()
    environment = client.post(f"/api/v1/projects/{second['id']}/environments", json={"name": "fixture", "base_url": "http://127.0.0.1:9"}, headers={"x-actor": "alice"}).json()
    case = client.post(f"/api/v1/projects/{second['id']}/test-cases", json={"name": "health", "payload": {"method": "GET", "url": "/health"}}, headers={"x-actor": "alice"}).json()
    run = client.post(f"/api/v1/projects/{second['id']}/runs", json={"environment_id": environment["id"], "test_case_version_id": case["versions"][0]["id"], "idempotency_key": "n6-cross-project"}, headers={"x-actor": "alice"}).json()
    assert first["id"] != second["id"]
    assert client.get(f"/api/v1/runs/{run['id']}/diagnostics", headers={"x-actor": "bob"}).status_code == 404
