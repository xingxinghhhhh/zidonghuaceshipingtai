"""Docker task-container runtime for the fixed declaration-only API runner."""

import json
import os
import time
from typing import Any

from backend.app.config import get_settings
from backend.app.execution import RequestResult
from backend.app.schemas import ApiCaseV1, ApiCaseV2
from backend.app.variables import ResolvedCase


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

    def run(self, case: ApiCaseV1 | ApiCaseV2 | ResolvedCase, request_url: str, timeout_seconds: int) -> RequestResult:
        resolved = case if isinstance(case, ResolvedCase) else ResolvedCase(case)
        request_case = resolved.case
        use_stdin = isinstance(request_case, ApiCaseV2)
        payload = {
            "case": request_case.model_dump(mode="json"),
            "request_url": request_url,
            "timeout_seconds": timeout_seconds,
        }
        if use_stdin:
            payload["protocol_version"] = "task-request-v2"
            payload["secret_values"] = list(resolved.secret_values)
        container: Any | None = None
        result: RequestResult | None = None
        try:
            container = self.client.containers.run(
                image=self.settings.task_image,
                command=["sleep", str(max(1, timeout_seconds + self.settings.task_timeout_grace_seconds + 2))]
                if use_stdin
                else ["python", "-m", "worker.app.task_runner"],
                environment={"TASK_ALLOWED_HOSTS": self.settings.task_allowed_hosts}
                if use_stdin
                else {"TASK_PAYLOAD": json.dumps(payload, separators=(",", ":")), "TASK_ALLOWED_HOSTS": self.settings.task_allowed_hosts},
                user="10001:10001",
                network=self._network(),
                detach=True,
                stdin_open=use_stdin,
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
                labels={"com.enterprise.testops.task": "api-case-v2" if use_stdin else "api-case-v1"},
            )
            try:
                if use_stdin:
                    exec_id = self.client.api.exec_create(
                        container.id,
                        ["sh", "-c", "stty -echo; exec python -m worker.app.task_runner"],
                        stdin=True,
                        tty=True,
                    )["Id"]
                    stream = self.client.api.exec_start(exec_id, tty=True, stream=False, socket=True)
                    raw_socket = getattr(stream, "_sock", stream)
                    raw_socket.settimeout(timeout_seconds + self.settings.task_timeout_grace_seconds)
                    raw_socket.sendall(json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n")
                    chunks: list[bytes] = []
                    deadline = time.monotonic() + timeout_seconds + self.settings.task_timeout_grace_seconds
                    while time.monotonic() < deadline:
                        chunk = raw_socket.recv(64 * 1024)
                        if not chunk:
                            break
                        chunks.append(bytes(chunk))
                        if b"task-result-v1" in b"".join(chunks):
                            break
                    logs = b"".join(chunks)
                    try:
                        stream.close()
                    except OSError:
                        pass
                    deadline = time.monotonic() + 2
                    exec_info: dict[str, Any] = {}
                    while time.monotonic() < deadline:
                        exec_info = self.client.api.exec_inspect(exec_id)
                        if not exec_info.get("Running"):
                            break
                        time.sleep(0.05)
                    wait_result = {"StatusCode": int(exec_info.get("ExitCode", 0))}
                else:
                    wait_result = container.wait(timeout=timeout_seconds + self.settings.task_timeout_grace_seconds)
                    logs = container.logs(stdout=True, stderr=True)
            except Exception as exc:  # noqa: BLE001 - Docker SDK exceptions vary by daemon/API version.
                if "Timeout" in type(exc).__name__:
                    try:
                        container.kill()
                    except Exception as kill_exc:  # noqa: BLE001 - preserve timeout result while cleanup continues.
                        return RequestResult("infra_error", "task_container_kill_failed", {"error": type(kill_exc).__name__})
                    return RequestResult("timeout", "task_container_timeout", {"error": "task container timeout"})
                return RequestResult("infra_error", "task_container_runtime_error", {"error": type(exc).__name__})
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
