"""Compatibility facade for tests and older local callers.

Production Workers use ``runtime_client`` and never construct this facade.
Docker implementation lives under the isolated task-runtime package.
"""

from __future__ import annotations

import json

from backend.app.config import get_settings
from backend.app.execution import RequestResult
from backend.app.schemas import ApiCaseV1, ApiCaseV2
from backend.app.variables import ResolvedCase
from runtime.app.container_runtime import DockerTaskExecutor
from runtime.app.policy import RuntimePolicy


class TaskContainerRuntime:
    def __init__(self, client: object) -> None:
        settings = get_settings()
        network = settings.task_container_network or settings.task_runtime_network or "default"
        policy = RuntimePolicy(
            image=settings.task_image,
            allowed_images=frozenset({settings.task_image}),
            network=network,
            cpu_limit=settings.task_cpu_limit,
            memory_limit=settings.task_memory_limit,
            pids_limit=settings.task_pids_limit,
            timeout_grace_seconds=settings.task_timeout_grace_seconds,
            allowed_hosts=settings.task_allowed_hosts,
            max_input_bytes=settings.task_runtime_max_input_bytes,
        )
        self.executor = DockerTaskExecutor(client, policy)

    def run(self, case: ApiCaseV1 | ApiCaseV2 | ResolvedCase, request_url: str, timeout_seconds: int) -> RequestResult:
        resolved = case if isinstance(case, ResolvedCase) else ResolvedCase(case)
        request_case = resolved.case
        payload: dict[str, object] = {
            "case": request_case.model_dump(mode="json"),
            "request_url": request_url,
            "timeout_seconds": timeout_seconds,
        }
        use_stdin = isinstance(request_case, ApiCaseV2)
        if use_stdin:
            payload["protocol_version"] = "task-request-v2"
            payload["secret_values"] = list(resolved.secret_values)
        result = self.executor.run(
            json.dumps(payload, separators=(",", ":")).encode(),
            use_stdin=use_stdin,
            timeout_seconds=timeout_seconds,
        )
        compatibility_codes = {
            "runtime_container_start_failed": "task_container_start_failed",
            "request_timeout": "task_container_timeout",
        }
        mapped = compatibility_codes.get(result.error_code) if result.error_code is not None else None
        return RequestResult(result.status, mapped or result.error_code, result.response)
