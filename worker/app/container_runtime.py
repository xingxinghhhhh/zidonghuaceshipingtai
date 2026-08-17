"""Docker task-container runtime for the fixed declaration-only API runner."""

import json
import os
from typing import Any

from backend.app.config import get_settings
from backend.app.execution import RequestResult
from backend.app.schemas import ApiCaseV1


class TaskContainerRuntime:
    def __init__(self, client: Any | None = None) -> None:
        if client is None:
            import docker

            client = docker.from_env()
        self.client = client
        self.settings = get_settings()

    def _network(self) -> str | None:
        if self.settings.task_container_network:
            return self.settings.task_container_network
        hostname = os.environ.get("HOSTNAME")
        if not hostname:
            return None
        info = self.client.api.inspect_container(hostname)
        networks = info.get("NetworkSettings", {}).get("Networks", {})
        return next(iter(networks), None)

    def run(self, case: ApiCaseV1, request_url: str, timeout_seconds: int) -> RequestResult:
        payload = {
            "case": case.model_dump(mode="json"),
            "request_url": request_url,
            "timeout_seconds": timeout_seconds,
        }
        container: Any | None = None
        result: RequestResult | None = None
        try:
            container = self.client.containers.run(
                image=self.settings.task_image,
                command=["python", "-m", "worker.app.task_runner"],
                environment={
                    "TASK_PAYLOAD": json.dumps(payload, separators=(",", ":")),
                    "TASK_ALLOWED_HOSTS": self.settings.task_allowed_hosts,
                },
                user="10001:10001",
                network=self._network(),
                detach=True,
                remove=False,
                auto_remove=False,
                privileged=False,
                read_only=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                nano_cpus=self.settings.task_cpu_limit,
                mem_limit=self.settings.task_memory_limit,
                pids_limit=self.settings.task_pids_limit,
                tmpfs={"/tmp": "size=16m,mode=1777"},
                labels={"com.enterprise.testops.task": "api-case-v1"},
            )
            try:
                wait_result = container.wait(timeout=timeout_seconds + self.settings.task_timeout_grace_seconds)
            except Exception as exc:  # noqa: BLE001 - Docker SDK exceptions vary by daemon/API version.
                if "Timeout" in type(exc).__name__:
                    try:
                        container.kill()
                    except Exception as kill_exc:  # noqa: BLE001 - preserve timeout result while cleanup continues.
                        return RequestResult("infra_error", "task_container_kill_failed", {"error": type(kill_exc).__name__})
                    return RequestResult("timeout", "task_container_timeout", {"error": "task container timeout"})
                return RequestResult("infra_error", "task_container_runtime_error", {"error": type(exc).__name__})
            logs = container.logs(stdout=True, stderr=True)
            exit_code = int(wait_result.get("StatusCode", 1))
            if exit_code != 0:
                return RequestResult("infra_error", "task_container_exit", {"error": f"exit_code_{exit_code}"})
            lines = [line.strip() for line in bytes(logs).splitlines() if line.strip()]
            if not lines:
                return RequestResult("infra_error", "task_container_protocol_error", {"error": "empty task result"})
            envelope = json.loads(lines[-1].decode("utf-8"))
            if envelope.get("protocol_version") != "task-result-v1":
                return RequestResult("infra_error", "task_container_protocol_error", {"error": "unsupported task result protocol"})
            status = envelope.get("status")
            if status not in {"passed", "failed", "timeout", "infra_error"} or not isinstance(envelope.get("response"), dict):
                return RequestResult("infra_error", "task_container_protocol_error", {"error": "invalid task result envelope"})
            result = RequestResult(status, envelope.get("error_code"), envelope["response"])
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            result = RequestResult("infra_error", "task_container_start_failed", {"error": type(exc).__name__})
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:  # noqa: BLE001 - cleanup must not mask the task result.
                    result = RequestResult("infra_error", "task_container_cleanup_failed", {"error": "container cleanup failed"})
        return result or RequestResult("infra_error", "task_container_start_failed", {"error": "no task result"})
