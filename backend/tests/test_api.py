from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from backend.app import storage
from backend.app.db import Base, engine
from backend.app.main import app
from backend.app.storage import ArtifactStore


def setup_function() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def test_project_case_run_idempotency_and_artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARTIFACT_ROOT", str(tmp_path / "artifacts"))
    client = TestClient(app)
    project = client.post("/api/v1/projects", json={"name": "N1"}, headers={"x-actor": "alice"})
    assert project.status_code == 201
    project_id = project.json()["id"]
    environment = client.post(f"/api/v1/projects/{project_id}/environments", json={"name": "fixture", "base_url": "http://127.0.0.1:9"}, headers={"x-actor": "alice"})
    assert environment.status_code == 201
    case = client.post(f"/api/v1/projects/{project_id}/test-cases", json={"name": "health", "payload": {"method": "GET", "url": "/health", "assertions": [{"type": "status_code", "expected": 200}]}}, headers={"x-actor": "alice"})
    assert case.status_code == 201
    version_id = case.json()["versions"][0]["id"]
    first = client.post(f"/api/v1/projects/{project_id}/runs", json={"environment_id": environment.json()["id"], "test_case_version_id": version_id, "idempotency_key": "same-key"}, headers={"x-actor": "alice"})
    second = client.post(f"/api/v1/projects/{project_id}/runs", json={"environment_id": environment.json()["id"], "test_case_version_id": version_id, "idempotency_key": "same-key"}, headers={"x-actor": "alice"})
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] == second.json()["id"]


def test_project_isolation() -> None:
    client = TestClient(app)
    first = client.post("/api/v1/projects", json={"name": "one"}, headers={"x-actor": "alice"}).json()
    second = client.get(f"/api/v1/projects/{first['id']}", headers={"x-actor": "bob"})
    assert second.status_code == 403


def _run_request(client: TestClient, actor: str = "alice", key: str = "same-key") -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]:
    project = client.post("/api/v1/projects", json={"name": "run-project"}, headers={"x-actor": actor}).json()
    environment = client.post(
        f"/api/v1/projects/{project['id']}/environments",
        json={"name": "fixture", "base_url": "http://127.0.0.1:9"},
        headers={"x-actor": actor},
    ).json()
    case = client.post(
        f"/api/v1/projects/{project['id']}/test-cases",
        json={"name": "health", "payload": {"method": "GET", "url": "/health"}},
        headers={"x-actor": actor},
    ).json()
    version_id = case["versions"][0]["id"]
    return project, environment, case, version_id


def test_idempotency_key_reuse_with_different_request_is_rejected() -> None:
    client = TestClient(app)
    project, environment, _case, version_id = _run_request(client)
    first = client.post(
        f"/api/v1/projects/{project['id']}/runs",
        json={"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "same-key"},
        headers={"x-actor": "alice"},
    )
    conflict = client.post(
        f"/api/v1/projects/{project['id']}/runs",
        json={"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "same-key", "timeout_seconds": 10},
        headers={"x-actor": "alice"},
    )
    assert first.status_code == 201
    assert conflict.status_code == 409


def test_cross_project_run_and_artifact_access_is_rejected() -> None:
    client = TestClient(app)
    project, environment, _case, version_id = _run_request(client, actor="alice", key="a")
    run = client.post(
        f"/api/v1/projects/{project['id']}/runs",
        json={"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "a"},
        headers={"x-actor": "alice"},
    ).json()
    other = client.post("/api/v1/projects", json={"name": "other"}, headers={"x-actor": "bob"}).json()
    assert client.get(f"/api/v1/runs/{run['id']}", headers={"x-actor": "bob"}).status_code == 403
    assert client.get(f"/api/v1/runs/{run['id']}/artifacts", headers={"x-actor": "bob"}).status_code == 403
    assert client.get(f"/api/v1/projects/{other['id']}", headers={"x-actor": "alice"}).status_code == 403
    assert client.get(f"/api/v1/projects/{project['id']}/audit", headers={"x-actor": "bob"}).status_code == 403


def test_readyz_declares_local_mode() -> None:
    response = TestClient(app).get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "mode": "local"}


def test_environment_rejects_embedded_credentials() -> None:
    client = TestClient(app)
    project = client.post("/api/v1/projects", json={"name": "environment"}, headers={"x-actor": "alice"}).json()
    response = client.post(
        f"/api/v1/projects/{project['id']}/environments",
        json={"name": "unsafe", "base_url": "https://user:password@example.com"},
        headers={"x-actor": "alice"},
    )
    assert response.status_code == 422


def test_artifact_listing_download_permissions_and_tamper_detection(tmp_path: Path) -> None:
    cast(ArtifactStore, storage.store).root = tmp_path / "artifacts"
    client = TestClient(app)
    project, environment, _case, version_id = _run_request(client)
    run_response = client.post(
        f"/api/v1/projects/{project['id']}/runs",
        json={"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "artifacts"},
        headers={"x-actor": "alice"},
    )
    run = run_response.json()
    artifacts = client.get(f"/api/v1/runs/{run['id']}/artifacts", headers={"x-actor": "alice"})
    assert artifacts.status_code == 200
    assert len(artifacts.json()) == 4
    first = artifacts.json()[0]
    download = client.get(f"/api/v1/artifacts/{first['id']}/download", headers={"x-actor": "alice"})
    assert download.status_code == 200
    assert len(download.content) == first["byte_size"]
    assert client.get(f"/api/v1/artifacts/{first['id']}/download", headers={"x-actor": "bob"}).status_code == 403

    cast(ArtifactStore, storage.store)._path(first["object_key"]).write_bytes(b"tampered")
    assert client.get(f"/api/v1/runs/{run['id']}/artifacts", headers={"x-actor": "alice"}).status_code == 409
    assert client.get(f"/api/v1/artifacts/{first['id']}/download", headers={"x-actor": "alice"}).status_code == 409
