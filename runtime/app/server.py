"""Private task-runtime-v1 HTTP service.

The service is deliberately a narrow command surface, not a generic Docker
proxy. All container configuration is selected by RuntimePolicy; callers can
submit bytes and protocol metadata only.
"""

from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse

from backend.app.config import get_settings

from .container_runtime import DockerTaskExecutor
from .policy import RuntimePolicy
from .protocol import ExecutionRequest, HeartbeatRequest, RuntimeExecutionOut


def _utc() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class ExecutionRecord:
    runtime_execution_id: str
    request: ExecutionRequest
    created_at: datetime = field(default_factory=_utc)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    state: str = "accepted"
    error_code: str | None = None
    result: dict[str, Any] | None = None
    input_submitted: bool = False
    lease_deadline_at: datetime | None = None


class RuntimeStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._items: dict[str, ExecutionRecord] = {}
        self._by_key: dict[tuple[str, str, str], str] = {}

    def create(self, request: ExecutionRequest) -> tuple[ExecutionRecord, bool]:
        key = (request.execution_key.run_id, request.execution_key.attempt_id, request.execution_key.lease_id)
        with self._lock:
            existing_id = self._by_key.get(key)
            if existing_id:
                existing = self._items[existing_id]
                if existing.request.model_dump(exclude={"deadline_at"}) != request.model_dump(exclude={"deadline_at"}):
                    raise HTTPException(status_code=409, detail="execution_conflict")
                return existing, True
            item = ExecutionRecord(str(uuid4()), request, lease_deadline_at=request.deadline_at)
            self._items[item.runtime_execution_id] = item
            self._by_key[key] = item.runtime_execution_id
            return item, False

    def get(self, runtime_id: str) -> ExecutionRecord:
        with self._lock:
            item = self._items.get(runtime_id)
            if item is None:
                raise HTTPException(status_code=404, detail="runtime_execution_not_found")
            return item


def _authorized(authorization: str | None) -> None:
    token = get_settings().task_runtime_service_token
    supplied = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
    if not token or not secrets.compare_digest(supplied, token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid runtime credentials")


def _out(item: ExecutionRecord) -> RuntimeExecutionOut:
    return RuntimeExecutionOut(
        protocol_version="task-runtime-v1",
        runtime_execution_id=item.runtime_execution_id,
        execution_key=item.request.execution_key,
        state=item.state,  # type: ignore[arg-type]
        error_code=item.error_code,
        created_at=item.created_at,
        started_at=item.started_at,
        finished_at=item.finished_at,
        result=item.result,
    )


def create_app(*, executor: Any | None = None) -> FastAPI:
    app = FastAPI(title="enterprise-testops-task-runtime", docs_url=None, redoc_url=None)
    store = RuntimeStore()
    app.state.runtime_store = store
    app.state.executor = executor

    def execute_item(item: ExecutionRecord, raw: bytes) -> None:
        try:
            task_executor = app.state.executor
            if task_executor is None:
                import docker

                policy = RuntimePolicy.from_settings()
                if len(raw) > policy.max_input_bytes:
                    raise ValueError("input too large")
                task_executor = DockerTaskExecutor(docker.from_env(), policy)
            result = task_executor.run(
                raw,
                use_stdin=item.request.input_mode == "task_request_stdin",
                timeout_seconds=max(1, int((item.request.deadline_at - _utc()).total_seconds())),
            )
            if item.state == "cancelled":
                return
            item.state = result.status
            item.error_code = result.error_code
            item.result = {
                "protocol_version": "task-result-v1",
                "status": result.status,
                "error_code": result.error_code,
                "response": result.response,
            }
        except Exception as exc:  # noqa: BLE001 - fail closed without echoing input.
            item.state = "infra_error"
            item.error_code = "runtime_protocol_error" if isinstance(exc, ValueError) else "runtime_container_error"
            item.result = {
                "protocol_version": "task-result-v1",
                "status": "infra_error",
                "error_code": item.error_code,
                "response": {"error": type(exc).__name__},
            }
        item.finished_at = _utc()

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/internal/runtime/v1/executions", response_model=RuntimeExecutionOut, status_code=202)
    def create_execution(payload: ExecutionRequest, authorization: str | None = Header(default=None)) -> RuntimeExecutionOut:
        _authorized(authorization)
        if payload.case_protocol == "api-case-v1" and payload.input_mode != "task_payload_env":
            raise HTTPException(status_code=422, detail="protocol_input_mode_mismatch")
        if payload.case_protocol == "api-case-v2" and payload.input_mode != "task_request_stdin":
            raise HTTPException(status_code=422, detail="protocol_input_mode_mismatch")
        item, _ = store.create(payload)
        return _out(item)

    @app.put("/internal/runtime/v1/executions/{runtime_execution_id}/input")
    async def submit_input(runtime_execution_id: str, request: Request, authorization: str | None = Header(default=None)) -> JSONResponse:
        _authorized(authorization)
        item = store.get(runtime_execution_id)
        if item.input_submitted:
            raise HTTPException(status_code=409, detail="input_already_submitted")
        raw = await request.body()
        if len(raw) != item.request.input_byte_size or sha256(raw).hexdigest() != item.request.input_sha256:
            raise HTTPException(status_code=422, detail="input_integrity_failed")
        if len(raw) > get_settings().task_runtime_max_input_bytes:
            raise HTTPException(status_code=413, detail="input_too_large")
        item.input_submitted = True
        item.state = "running"
        item.started_at = _utc()
        threading.Thread(target=execute_item, args=(item, raw), daemon=True).start()
        return JSONResponse({"execution": _out(item).model_dump(mode="json"), "result": None})

    @app.get("/internal/runtime/v1/executions/{runtime_execution_id}", response_model=RuntimeExecutionOut)
    def get_execution(runtime_execution_id: str, authorization: str | None = Header(default=None)) -> RuntimeExecutionOut:
        _authorized(authorization)
        return _out(store.get(runtime_execution_id))

    @app.post("/internal/runtime/v1/executions/{runtime_execution_id}/cancel", response_model=RuntimeExecutionOut)
    def cancel_execution(runtime_execution_id: str, authorization: str | None = Header(default=None)) -> RuntimeExecutionOut:
        _authorized(authorization)
        item = store.get(runtime_execution_id)
        if item.state in {"accepted", "running"}:
            item.state = "cancelled"
            item.error_code = "cancelled"
            item.finished_at = _utc()
        return _out(item)

    @app.post("/internal/runtime/v1/executions/{runtime_execution_id}/heartbeat", response_model=RuntimeExecutionOut)
    def heartbeat_execution(runtime_execution_id: str, payload: HeartbeatRequest, authorization: str | None = Header(default=None)) -> RuntimeExecutionOut:
        _authorized(authorization)
        item = store.get(runtime_execution_id)
        if item.state in {"accepted", "running"}:
            item.lease_deadline_at = payload.deadline_at
        return _out(item)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8081)
