from datetime import datetime, timezone
from hashlib import sha256

import pytest
from pydantic import ValidationError

from runtime.app.protocol import ExecutionRequest


def request(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "protocol_version": "task-runtime-v1",
        "execution_key": {"run_id": "r", "attempt_id": "a", "lease_id": "l", "celery_task_id": "c"},
        "case_protocol": "api-case-v1",
        "input_mode": "task_payload_env",
        "input_sha256": sha256(b"{}").hexdigest(),
        "input_byte_size": 2,
        "deadline_at": datetime.now(timezone.utc).isoformat(),
    }
    value.update(overrides)
    return value


def test_runtime_protocol_rejects_arbitrary_docker_fields() -> None:
    with pytest.raises(ValidationError):
        ExecutionRequest.model_validate(request(command=["sh"]))


def test_runtime_protocol_requires_matching_input_channel() -> None:
    payload = ExecutionRequest.model_validate(request())
    assert payload.protocol_version == "task-runtime-v1"
    with pytest.raises(ValidationError):
        ExecutionRequest.model_validate(request(input_byte_size=0))
