import json
import time
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Any

from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.execution import RequestResult
from runtime.app.server import create_app


class FakeExecutor:
    def __init__(self, result: RequestResult) -> None:
        self.result = result
        self.payloads: list[bytes] = []
        self.use_stdin: list[bool] = []

    def run(self, payload: bytes, *, use_stdin: bool, timeout_seconds: int) -> RequestResult:
        self.payloads.append(payload)
        self.use_stdin.append(use_stdin)
        return self.result


def envelope(*, protocol: str = "api-case-v1", mode: str = "task_payload_env", body: bytes = b"{}") -> dict[str, object]:
    return {
        "protocol_version": "task-runtime-v1",
        "execution_key": {"run_id": "r", "attempt_id": "a", "lease_id": "l", "celery_task_id": "c"},
        "case_protocol": protocol,
        "input_mode": mode,
        "input_sha256": sha256(body).hexdigest(),
        "input_byte_size": len(body),
        "deadline_at": (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat(),
    }


def test_runtime_auth_idempotency_integrity_and_single_input(monkeypatch: Any) -> None:
    monkeypatch.setenv("TASK_RUNTIME_SERVICE_TOKEN", "runtime-test-token")
    get_settings.cache_clear()
    fake = FakeExecutor(RequestResult("passed", None, {"status_code": 200}))
    client = TestClient(create_app(executor=fake))
    body = json.dumps({"safe": True}).encode()
    headers = {"Authorization": "Bearer runtime-test-token"}
    assert client.post("/internal/runtime/v1/executions", json=envelope(), headers={}).status_code == 401
    created = client.post("/internal/runtime/v1/executions", json=envelope(body=body), headers=headers)
    assert created.status_code == 202
    runtime_id = created.json()["runtime_execution_id"]
    duplicate = client.post("/internal/runtime/v1/executions", json=envelope(body=body), headers=headers)
    assert duplicate.status_code == 202
    assert duplicate.json()["runtime_execution_id"] == runtime_id
    assert client.put(f"/internal/runtime/v1/executions/{runtime_id}/input", content=b"bad", headers=headers).status_code == 422
    submitted = client.put(f"/internal/runtime/v1/executions/{runtime_id}/input", content=body, headers=headers)
    assert submitted.status_code == 200
    for _ in range(20):
        state = client.get(f"/internal/runtime/v1/executions/{runtime_id}", headers=headers).json()
        if state["state"] == "passed":
            break
        time.sleep(0.01)
    assert state["result"]["protocol_version"] == "task-result-v1"
    assert client.put(f"/internal/runtime/v1/executions/{runtime_id}/input", content=body, headers=headers).status_code == 409
    assert b"safe" in fake.payloads[0]


def test_runtime_v2_marks_stdin_mode(monkeypatch: Any) -> None:
    monkeypatch.setenv("TASK_RUNTIME_SERVICE_TOKEN", "runtime-test-token")
    get_settings.cache_clear()
    fake = FakeExecutor(RequestResult("passed", None, {"status_code": 200}))
    client = TestClient(create_app(executor=fake))
    body = b'{"protocol_version":"task-request-v2"}'
    headers = {"Authorization": "Bearer runtime-test-token"}
    payload = envelope(protocol="api-case-v2", mode="task_request_stdin", body=body)
    created = client.post("/internal/runtime/v1/executions", json=payload, headers=headers)
    runtime_id = created.json()["runtime_execution_id"]
    assert client.put(f"/internal/runtime/v1/executions/{runtime_id}/input", content=body, headers=headers).status_code == 200
    for _ in range(20):
        if client.get(f"/internal/runtime/v1/executions/{runtime_id}", headers=headers).json()["state"] == "passed":
            break
        time.sleep(0.01)
    assert fake.use_stdin == [True]
