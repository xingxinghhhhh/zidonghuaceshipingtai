"""Strict task-runtime-v1 protocol models and redacted result validation."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExecutionKey(StrictModel):
    run_id: str = Field(min_length=1, max_length=200)
    attempt_id: str = Field(min_length=1, max_length=200)
    lease_id: str = Field(min_length=1, max_length=200)
    celery_task_id: str = Field(min_length=1, max_length=200)


class ExecutionRequest(StrictModel):
    protocol_version: Literal["task-runtime-v1"]
    execution_key: ExecutionKey
    case_protocol: Literal["api-case-v1", "api-case-v2"]
    input_mode: Literal["task_payload_env", "task_request_stdin"]
    input_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    input_byte_size: int = Field(ge=1, le=1_048_576)
    deadline_at: datetime


class RuntimeExecutionOut(StrictModel):
    protocol_version: Literal["task-runtime-v1"]
    runtime_execution_id: str
    execution_key: ExecutionKey
    state: Literal["accepted", "running", "passed", "failed", "timeout", "cancelled", "infra_error"]
    error_code: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result: dict[str, Any] | None = None


class RuntimeResult(StrictModel):
    protocol_version: Literal["task-result-v1"]
    status: Literal["passed", "failed", "timeout", "infra_error"]
    error_code: str | None = None
    response: dict[str, Any]


class HeartbeatRequest(StrictModel):
    deadline_at: datetime
