import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient

from backend.app.db import Base, engine
from backend.app.main import app
from backend.app.storage import ArtifactStore


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b'{"status":"ok"}'
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: object) -> None:
        return


class SensitiveResponseHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b'{"token":"dont-leak","nested":{"password":"also-secret"}}'
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: object) -> None:
        return


class SlowResponseHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        time.sleep(2)
        body = b'{"status":"slow"}'
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: object) -> None:
        return


def setup_function() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def test_api_run_produces_result_and_junit_artifacts(tmp_path: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        from backend.app import storage

        cast("ArtifactStore", storage.store).root = tmp_path / "artifacts"
        client = TestClient(app)
        project = client.post("/api/v1/projects", json={"name": "execution"}, headers={"x-actor": "alice"}).json()
        project_id = project["id"]
        base_url = f"http://127.0.0.1:{server.server_port}"
        environment = client.post(f"/api/v1/projects/{project_id}/environments", json={"name": "fixture", "base_url": base_url}, headers={"x-actor": "alice"}).json()
        case = client.post(f"/api/v1/projects/{project_id}/test-cases", json={"name": "health", "payload": {"method": "GET", "url": "/health", "assertions": [{"type": "status_code", "expected": 200}]}}, headers={"x-actor": "alice"}).json()
        version_id = case["versions"][0]["id"]
        response = client.post(f"/api/v1/projects/{project_id}/runs", json={"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "execution-1"}, headers={"x-actor": "alice"})
        assert response.status_code == 201
        run = client.get(f"/api/v1/runs/{response.json()['id']}", headers={"x-actor": "alice"}).json()
        assert run["status"] == "passed"
        assert {artifact["kind"] for artifact in run["artifacts"]} == {"result.json", "request-response.json", "junit.xml", "execution.log"}
        result_artifact = next(artifact for artifact in run["artifacts"] if artifact["kind"] == "result.json")
        result = json.loads(storage.store.get(result_artifact["object_key"]))
        assert result["status"] == "passed"
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_artifact_hash_tampering_is_detected(tmp_path: Path) -> None:
    storage_file = tmp_path / "result.json"
    storage_file.write_bytes(b"original")
    from backend.app.storage import ArtifactStore

    artifact_store = ArtifactStore(str(tmp_path / "root"))
    _path, digest = artifact_store.put("result.json", b"original")
    artifact_store._path(_path).write_bytes(b"tampered")
    assert artifact_store.verify(_path, digest) is False


def test_artifact_write_failure_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        from backend.app import storage

        cast("ArtifactStore", storage.store).root = tmp_path / "artifacts"
        monkeypatch.setattr(storage.store, "put", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")))
        client = TestClient(app)
        project = client.post("/api/v1/projects", json={"name": "evidence"}, headers={"x-actor": "alice"}).json()
        environment = client.post(f"/api/v1/projects/{project['id']}/environments", json={"name": "fixture", "base_url": f"http://127.0.0.1:{server.server_port}"}, headers={"x-actor": "alice"}).json()
        case = client.post(f"/api/v1/projects/{project['id']}/test-cases", json={"name": "health", "payload": {"method": "GET", "url": "/health"}}, headers={"x-actor": "alice"}).json()
        run_response = client.post(f"/api/v1/projects/{project['id']}/runs", json={"environment_id": environment["id"], "test_case_version_id": case["versions"][0]["id"], "idempotency_key": "evidence-1"}, headers={"x-actor": "alice"})
        run = client.get(f"/api/v1/runs/{run_response.json()['id']}", headers={"x-actor": "alice"}).json()
        assert run["status"] == "evidence_incomplete"
        assert run["attempts"][0]["error_code"] == "artifact_write_failed"
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_response_and_artifacts_are_redacted(tmp_path: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), SensitiveResponseHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        from backend.app import storage

        cast("ArtifactStore", storage.store).root = tmp_path / "artifacts"
        client = TestClient(app)
        project = client.post("/api/v1/projects", json={"name": "redaction"}, headers={"x-actor": "alice"}).json()
        environment = client.post(f"/api/v1/projects/{project['id']}/environments", json={"name": "fixture", "base_url": f"http://127.0.0.1:{server.server_port}"}, headers={"x-actor": "alice"}).json()
        case = client.post(f"/api/v1/projects/{project['id']}/test-cases", json={"name": "sensitive", "payload": {"method": "GET", "url": "/health"}}, headers={"x-actor": "alice"}).json()
        run_response = client.post(f"/api/v1/projects/{project['id']}/runs", json={"environment_id": environment["id"], "test_case_version_id": case["versions"][0]["id"], "idempotency_key": "redaction-1"}, headers={"x-actor": "alice"})
        run = client.get(f"/api/v1/runs/{run_response.json()['id']}", headers={"x-actor": "alice"}).json()
        response_artifact = next(item for item in run["artifacts"] if item["kind"] == "request-response.json")
        content = storage.store.get(response_artifact["object_key"]).decode()
        assert "dont-leak" not in content
        assert "also-secret" not in content
        assert "<redacted>" in content
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_request_timeout_converges_to_timeout(tmp_path: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowResponseHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        from backend.app import storage

        cast("ArtifactStore", storage.store).root = tmp_path / "artifacts"
        client = TestClient(app)
        project = client.post("/api/v1/projects", json={"name": "timeout"}, headers={"x-actor": "alice"}).json()
        environment = client.post(f"/api/v1/projects/{project['id']}/environments", json={"name": "slow", "base_url": f"http://127.0.0.1:{server.server_port}"}, headers={"x-actor": "alice"}).json()
        case = client.post(f"/api/v1/projects/{project['id']}/test-cases", json={"name": "slow", "payload": {"method": "GET", "url": "/slow", "timeout_seconds": 1}}, headers={"x-actor": "alice"}).json()
        run_response = client.post(f"/api/v1/projects/{project['id']}/runs", json={"environment_id": environment["id"], "test_case_version_id": case["versions"][0]["id"], "idempotency_key": "timeout-1", "timeout_seconds": 1}, headers={"x-actor": "alice"})
        run = client.get(f"/api/v1/runs/{run_response.json()['id']}", headers={"x-actor": "alice"}).json()
        assert run["status"] == "timeout"
        assert run["attempts"][0]["error_code"] == "request_timeout"
    finally:
        server.shutdown()
        thread.join(timeout=2)
