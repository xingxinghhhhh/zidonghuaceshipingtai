import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.db import Base, SessionLocal, engine
from backend.app.main import app
from backend.app.models import CIServiceToken
from backend.app.models import TestAttempt as RunAttempt
from backend.app.models import TestRun as RunModel


def setup_function() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def _project_case(client: TestClient, actor: str = "alice") -> tuple[dict, dict, str]:
    project = client.post("/api/v1/projects", json={"name": f"ci-{actor}"}, headers={"x-actor": actor}).json()
    environment = client.post(
        f"/api/v1/projects/{project['id']}/environments",
        json={"name": "fixture", "base_url": "http://fixture:8010"},
        headers={"x-actor": actor},
    ).json()
    case = client.post(
        f"/api/v1/projects/{project['id']}/test-cases",
        json={"name": "health", "payload": {"method": "GET", "url": "/health"}},
        headers={"x-actor": actor},
    ).json()
    return project, environment, case["versions"][0]["id"]


def _token(client: TestClient, project_id: str, scopes: list[str] | None = None) -> str:
    payload: dict[str, object] = {"name": "pipeline"}
    if scopes is not None:
        payload["scopes"] = scopes
    response = client.post(f"/api/v1/projects/{project_id}/ci-tokens", json=payload, headers={"x-actor": "alice"})
    assert response.status_code == 201
    return response.json()["token"]


def test_ci_token_is_project_bound_hashed_and_one_time() -> None:
    client = TestClient(app)
    project, environment, version_id = _project_case(client)
    raw = _token(client, project["id"])
    listed = client.get(f"/api/v1/projects/{project['id']}/ci-tokens", headers={"x-actor": "alice"})
    assert listed.status_code == 200
    assert "token" not in listed.json()[0]
    db = SessionLocal()
    stored = db.query(CIServiceToken).one()
    assert raw not in stored.token_hash
    assert len(stored.token_hash) == 64
    assert json.loads(stored.scopes_json) == ["run:read", "run:submit"]
    db.close()
    audit_text = client.get(f"/api/v1/projects/{project['id']}/audit", headers={"x-actor": "alice"}).text
    assert raw not in audit_text
    assert client.post(
        f"/api/v1/ci/projects/{project['id']}/runs",
        json={"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "ci-1"},
        headers={"Authorization": f"Bearer {raw}"},
    ).status_code == 201


def test_ci_auth_does_not_accept_session_or_spoof_headers() -> None:
    client = TestClient(app)
    project, environment, version_id = _project_case(client)
    payload = {"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "unauth"}
    assert client.post(f"/api/v1/ci/projects/{project['id']}/runs", json=payload, headers={"x-actor": "alice", "x-role": "platform_admin"}).status_code == 401
    assert TestClient(app).post(f"/api/v1/ci/projects/{project['id']}/runs", json=payload).status_code == 401


def test_ci_project_scope_and_run_scope_are_enforced() -> None:
    client = TestClient(app)
    first, environment, version_id = _project_case(client)
    second, _second_environment, _second_version = _project_case(client)
    token = _token(client, first["id"], ["run:submit"])
    payload = {"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "scope-1"}
    created = client.post(f"/api/v1/ci/projects/{first['id']}/runs", json=payload, headers={"Authorization": f"Bearer {token}"})
    assert created.status_code == 201
    assert client.get(f"/api/v1/ci/runs/{created.json()['id']}", headers={"Authorization": f"Bearer {token}"}).status_code == 403
    assert client.post(f"/api/v1/ci/projects/{second['id']}/runs", json=payload, headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_ci_idempotency_and_quality_gate_mapping() -> None:
    client = TestClient(app)
    project, environment, version_id = _project_case(client)
    token = _token(client, project["id"])
    headers = {"Authorization": f"Bearer {token}"}
    payload = {"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "same-ci", "source": "unit", "ref": "main", "commit": "abc123"}
    first = client.post(f"/api/v1/ci/projects/{project['id']}/runs", json=payload, headers=headers)
    second = client.post(f"/api/v1/ci/projects/{project['id']}/runs", json=payload, headers=headers)
    conflict = client.post(f"/api/v1/ci/projects/{project['id']}/runs", json={**payload, "timeout_seconds": 10}, headers=headers)
    assert first.status_code == 201
    assert second.status_code == 201 and second.json()["id"] == first.json()["id"]
    assert conflict.status_code == 409
    run_id = first.json()["id"]
    db = SessionLocal()
    run = db.get(RunModel, run_id)
    assert run is not None
    attempt = db.query(RunAttempt).filter(RunAttempt.run_id == run_id).one()
    for run_status, expected_status, expected_reason in [("queued", "pending", "run_in_progress"), ("passed", "passed", "passed"), ("failed", "failed", "assertion_failed"), ("timeout", "failed", "timeout"), ("infra_error", "failed", "infra_error"), ("evidence_incomplete", "failed", "evidence_incomplete"), ("cancelled", "failed", "cancelled")]:
        run.status = run_status
        attempt.error_code = None
        db.commit()
        gate = client.get(f"/api/v1/ci/runs/{run_id}/quality-gate", headers=headers)
        assert gate.status_code == 200
        assert gate.json()["status"] == expected_status
        assert gate.json()["reason"] == expected_reason
    db.close()


def test_ci_revoke_and_expiry_are_immediate() -> None:
    client = TestClient(app)
    project, environment, version_id = _project_case(client)
    raw = _token(client, project["id"])
    headers = {"Authorization": f"Bearer {raw}"}
    token_id = client.get(f"/api/v1/projects/{project['id']}/ci-tokens", headers={"x-actor": "alice"}).json()[0]["id"]
    revoked = client.post(f"/api/v1/projects/{project['id']}/ci-tokens/{token_id}/revoke", headers={"x-actor": "alice"})
    assert revoked.status_code == 200
    assert client.post(f"/api/v1/ci/projects/{project['id']}/runs", json={"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "revoked"}, headers=headers).status_code == 401

    raw_expiring = _token(client, project["id"])
    db = SessionLocal()
    expiring = db.query(CIServiceToken).order_by(CIServiceToken.created_at.desc()).first()
    assert expiring is not None
    expiring.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    db.close()
    assert client.post(f"/api/v1/ci/projects/{project['id']}/runs", json={"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "expired"}, headers={"Authorization": f"Bearer {raw_expiring}"}).status_code == 401


def test_ci_metadata_rejects_credential_markers() -> None:
    client = TestClient(app)
    project, environment, version_id = _project_case(client)
    raw = _token(client, project["id"])
    response = client.post(
        f"/api/v1/ci/projects/{project['id']}/runs",
        json={"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "safe", "source": "bearer secret"},
        headers={"Authorization": f"Bearer {raw}"},
    )
    assert response.status_code == 422
