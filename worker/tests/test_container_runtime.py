from typing import Any

from backend.app.execution import RequestResult
from backend.app.schemas import ApiCaseV1
from worker.app.container_runtime import TaskContainerRuntime

CASE = ApiCaseV1.model_validate({"method": "GET", "url": "/health", "assertions": [{"type": "status_code", "expected": 200}]})


class FakeContainer:
    def __init__(self, wait_result: dict[str, int], logs: bytes) -> None:
        self.wait_result = wait_result
        self.output = logs
        self.killed = False
        self.removed = False

    def wait(self, **_kwargs: object) -> dict[str, int]:
        return self.wait_result

    def logs(self, **_kwargs: object) -> bytes:
        return self.output

    def kill(self) -> None:
        self.killed = True

    def remove(self, **_kwargs: object) -> None:
        self.removed = True


class FakeContainers:
    def __init__(self, container: FakeContainer) -> None:
        self.container = container
        self.kwargs: dict[str, Any] = {}

    def run(self, **kwargs: Any) -> FakeContainer:
        self.kwargs = kwargs
        return self.container


class FakeClient:
    def __init__(self, container: FakeContainer) -> None:
        self.containers = FakeContainers(container)


def envelope(status: str = "passed", error_code: str | None = None) -> bytes:
    import json

    return json.dumps({"protocol_version": "task-result-v1", "status": status, "error_code": error_code, "response": {"status_code": 200}}).encode()


def test_task_container_uses_isolation_and_resource_limits() -> None:
    container = FakeContainer({"StatusCode": 0}, envelope())
    client = FakeClient(container)
    result = TaskContainerRuntime(client).run(CASE, "http://fixture:8010/health", 10)
    assert result == RequestResult("passed", None, {"status_code": 200})
    kwargs = client.containers.kwargs
    assert kwargs["privileged"] is False
    assert kwargs["read_only"] is True
    assert kwargs["cap_drop"] == ["ALL"]
    assert kwargs["security_opt"] == ["no-new-privileges:true"]
    assert kwargs["nano_cpus"] > 0
    assert kwargs["mem_limit"]
    assert kwargs["pids_limit"] > 0
    assert "volumes" not in kwargs
    assert "docker.sock" not in str(kwargs)
    assert container.removed is True


def test_task_container_exit_and_protocol_fail_closed() -> None:
    failed = FakeContainer({"StatusCode": 137}, b"")
    assert TaskContainerRuntime(FakeClient(failed)).run(CASE, "http://fixture:8010/health", 10).error_code == "task_container_exit"
    invalid = FakeContainer({"StatusCode": 0}, b"not-json\n")
    assert TaskContainerRuntime(FakeClient(invalid)).run(CASE, "http://fixture:8010/health", 10).error_code == "task_container_start_failed"


class TimeoutContainer(FakeContainer):
    def wait(self, **_kwargs: object) -> dict[str, int]:
        raise TimeoutError("timed out")


def test_task_container_timeout_kills_and_cleans_up() -> None:
    container = TimeoutContainer({"StatusCode": 0}, b"")
    result = TaskContainerRuntime(FakeClient(container)).run(CASE, "http://fixture:8010/health", 1)
    assert result.status == "timeout"
    assert result.error_code == "task_container_timeout"
    assert container.killed is True
    assert container.removed is True
