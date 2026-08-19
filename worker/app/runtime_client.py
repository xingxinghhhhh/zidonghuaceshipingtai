"""Worker-side client for the isolated task-runtime service.

This module deliberately contains no Docker dependency and never talks to the
Docker Engine. It sends only the fixed task protocol and receives a sanitized
task-result-v1 envelope.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Any
from uuid import uuid4

import httpx

from backend.app.config import get_settings
from backend.app.execution import RequestResult
from backend.app.schemas import ApiCaseV1, ApiCaseV2
from backend.app.variables import ResolvedCase


class TaskRuntimeClient:
    def __init__(self, run_id: str, attempt_id: str, lease_id: str, celery_task_id: str) -> None:
        self.settings = get_settings()
        self.run_id = run_id
        self.attempt_id = attempt_id
        self.lease_id = lease_id
        self.celery_task_id = celery_task_id or str(uuid4())

    def run(self, case: ApiCaseV1 | ApiCaseV2 | ResolvedCase, request_url: str, timeout_seconds: int) -> RequestResult:
        resolved = case if isinstance(case, ResolvedCase) else ResolvedCase(case)
        request_case = resolved.case
        use_stdin = isinstance(request_case, ApiCaseV2)
        payload: dict[str, Any] = {
            "case": request_case.model_dump(mode="json"),
            "request_url": request_url,
            "timeout_seconds": timeout_seconds,
        }
        protocol = "api-case-v2" if use_stdin else "api-case-v1"
        if use_stdin:
            payload["protocol_version"] = "task-request-v2"
            payload["secret_values"] = list(resolved.secret_values)
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {"Authorization": f"Bearer {self.settings.task_runtime_service_token}"}
        execution_key = {
            "run_id": self.run_id,
            "attempt_id": self.attempt_id,
            "lease_id": self.lease_id,
            "celery_task_id": self.celery_task_id,
        }
        body = {
            "protocol_version": "task-runtime-v1",
            "execution_key": execution_key,
            "case_protocol": protocol,
            "input_mode": "task_request_stdin" if use_stdin else "task_payload_env",
            "input_sha256": sha256(raw).hexdigest(),
            "input_byte_size": len(raw),
            "deadline_at": (datetime.now(timezone.utc) + timedelta(seconds=timeout_seconds + self.settings.task_timeout_grace_seconds)).isoformat(),
        }
        try:
            with httpx.Client(base_url=self.settings.task_runtime_url, headers=headers, timeout=timeout_seconds + self.settings.task_timeout_grace_seconds + 10) as client:
                created = client.post("/internal/runtime/v1/executions", json=body)
                if created.status_code == 409:
                    return RequestResult("infra_error", "runtime_execution_conflict", {"error": "execution conflict"})
                created.raise_for_status()
                runtime_id = str(created.json()["runtime_execution_id"])
                uploaded = client.put(
                    f"/internal/runtime/v1/executions/{runtime_id}/input",
                    content=raw,
                    headers={"Content-Type": "application/octet-stream"},
                )
                if uploaded.status_code >= 400:
                    return RequestResult("infra_error", "runtime_protocol_error", {"error": "runtime input rejected"})
                deadline = time.monotonic() + timeout_seconds + self.settings.task_timeout_grace_seconds + 10
                result: dict[str, Any] = {}
                while time.monotonic() < deadline:
                    current = client.get(f"/internal/runtime/v1/executions/{runtime_id}")
                    if current.status_code >= 400:
                        return RequestResult("infra_error", "runtime_protocol_error", {"error": "runtime query rejected"})
                    state = current.json()
                    if state.get("state") in {"passed", "failed", "timeout", "infra_error", "cancelled"}:
                        result = state.get("result") or {}
                        break
                    time.sleep(0.1)
                if result.get("protocol_version") != "task-result-v1":
                    return RequestResult("infra_error", "runtime_protocol_error", {"error": "invalid task result"})
                status = result.get("status")
                if status not in {"passed", "failed", "timeout", "infra_error"} or not isinstance(result.get("response"), dict):
                    return RequestResult("infra_error", "runtime_protocol_error", {"error": "invalid task result"})
                return RequestResult(status, result.get("error_code"), result["response"])
        except httpx.TimeoutException:
            return RequestResult("timeout", "request_timeout", {"error": "request timeout"})
        except (httpx.HTTPError, OSError, RuntimeError, ValueError, TypeError) as exc:
            return RequestResult("infra_error", "runtime_unavailable", {"error": type(exc).__name__})
