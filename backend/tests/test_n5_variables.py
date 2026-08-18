import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar, cast

from fastapi.testclient import TestClient

from backend.app import storage
from backend.app.db import SessionLocal
from backend.app.main import app
from backend.app.models import EnvironmentSecret
from backend.app.storage import ArtifactStore


class VariableEchoHandler(BaseHTTPRequestHandler):
    requests: ClassVar[list[dict[str, object]]] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length).decode()
        request = {"header": self.headers.get("x-fixture-token"), "variable": self.headers.get("x-tenant"), "body": body}
        self.__class__.requests.append(request)
        response = json.dumps({"received": request}, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def do_GET(self) -> None:
        self.__class__.requests.append({"method": "GET"})
        self.send_response(200)
        self.send_header("content-length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, _format: str, *_args: object) -> None:
        return


def setup_function() -> None:
    from backend.app.db import Base, engine

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    VariableEchoHandler.requests = []


def _create_context(client: TestClient, base_url: str) -> tuple[dict[str, object], dict[str, object]]:
    project = client.post("/api/v1/projects", json={"name": "n5"}, headers={"x-actor": "alice"}).json()
    environment = client.post(
        f"/api/v1/projects/{project['id']}/environments",
        json={"name": "fixture", "base_url": base_url, "variables": {"tenant": "acme"}},
        headers={"x-actor": "alice"},
    ).json()
    return project, environment


def test_secret_is_encrypted_write_only_and_v2_is_resolved_and_redacted(tmp_path: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), VariableEchoHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cast(ArtifactStore, storage.store).root = tmp_path / "artifacts"
        client = TestClient(app)
        project, environment = _create_context(client, f"http://127.0.0.1:{server.server_port}")
        secret_value = "n5-fixture-secret-42"
        secret_response = client.put(
            f"/api/v1/environments/{environment['id']}/secrets/api_token",
            json={"value": secret_value},
            headers={"x-actor": "alice"},
        )
        assert secret_response.status_code == 200
        assert secret_value not in secret_response.text
        assert client.get(f"/api/v1/environments/{environment['id']}/secrets", headers={"x-actor": "alice"}).json()[0]["configured"] is True
        env_view = client.get(f"/api/v1/environments/{environment['id']}", headers={"x-actor": "alice"}).json()
        assert env_view["variables"] == {"tenant": "acme"}
        with SessionLocal() as db:
            row = db.query(EnvironmentSecret).filter(EnvironmentSecret.name == "api_token").one()
            assert secret_value not in row.ciphertext
            assert secret_value not in row.nonce

        case = client.post(
            f"/api/v1/projects/{project['id']}/test-cases",
            json={
                "name": "secret echo",
                "schema_version": "api-case-v2",
                "payload": {
                    "method": "POST",
                    "url": "/echo",
                    "headers": {"x-fixture-token": "{{secret.api_token}}", "x-tenant": "{{var.tenant}}"},
                    "body": {"value": "{{secret.api_token}}"},
                    "assertions": [{"type": "status_code", "expected": 200}],
                },
            },
            headers={"x-actor": "alice"},
        ).json()
        assert case["versions"][0]["schema_version"] == "api-case-v2"
        run = client.post(
            f"/api/v1/projects/{project['id']}/runs",
            json={"environment_id": environment["id"], "test_case_version_id": case["versions"][0]["id"], "idempotency_key": "n5-secret"},
            headers={"x-actor": "alice"},
        ).json()
        run = client.get(f"/api/v1/runs/{run['id']}", headers={"x-actor": "alice"}).json()
        assert run["status"] == "passed"
        assert VariableEchoHandler.requests[-1]["header"] == secret_value
        assert VariableEchoHandler.requests[-1]["variable"] == "acme"
        artifacts = client.get(f"/api/v1/runs/{run['id']}/artifacts", headers={"x-actor": "alice"}).json()
        contents = [storage.store.get(item["object_key"]).decode() for item in artifacts]
        assert all(secret_value not in content for content in contents)
        assert any("<redacted>" in content for content in contents)
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_missing_v2_reference_fails_closed_without_request(tmp_path: Path) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), VariableEchoHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cast(ArtifactStore, storage.store).root = tmp_path / "artifacts"
        client = TestClient(app)
        project, environment = _create_context(client, f"http://127.0.0.1:{server.server_port}")
        case = client.post(
            f"/api/v1/projects/{project['id']}/test-cases",
            json={"name": "missing", "schema_version": "api-case-v2", "payload": {"method": "GET", "url": "/health", "headers": {"x-tenant": "{{var.missing}}"}}},
            headers={"x-actor": "alice"},
        ).json()
        run = client.post(
            f"/api/v1/projects/{project['id']}/runs",
            json={"environment_id": environment["id"], "test_case_version_id": case["versions"][0]["id"], "idempotency_key": "n5-missing"},
            headers={"x-actor": "alice"},
        ).json()
        run = client.get(f"/api/v1/runs/{run['id']}", headers={"x-actor": "alice"}).json()
        assert run["status"] == "infra_error"
        assert run["attempts"][0]["error_code"] == "configuration_error"
        assert VariableEchoHandler.requests == []
    finally:
        server.shutdown()
        thread.join(timeout=2)


def test_secret_metadata_permissions_do_not_expose_plaintext() -> None:
    client = TestClient(app)
    project, environment = _create_context(client, "http://fixture:8010")
    assert client.put(f"/api/v1/environments/{environment['id']}/secrets/key", json={"value": "permission-secret"}, headers={"x-actor": "alice"}).status_code == 200
    client.get(f"/api/v1/projects/{project['id']}", headers={"x-actor": "tester-n5"})
    client.get(f"/api/v1/projects/{project['id']}", headers={"x-actor": "viewer-n5"})
    assert client.post(f"/api/v1/projects/{project['id']}/members", json={"username": "tester-n5", "role": "tester"}, headers={"x-actor": "alice"}).status_code == 200
    assert client.post(f"/api/v1/projects/{project['id']}/members", json={"username": "viewer-n5", "role": "viewer"}, headers={"x-actor": "alice"}).status_code == 200
    tester = {"x-actor": "tester-n5"}
    viewer = {"x-actor": "viewer-n5"}
    assert client.get(f"/api/v1/environments/{environment['id']}/secrets", headers=tester).status_code == 200
    assert client.put(f"/api/v1/environments/{environment['id']}/secrets/key", json={"value": "new-secret"}, headers=tester).status_code == 403
    assert client.get(f"/api/v1/environments/{environment['id']}/secrets", headers=viewer).status_code == 403
