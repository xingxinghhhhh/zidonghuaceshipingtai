"""Docker SDK implementation that is private to task-runtime."""

from __future__ import annotations

import json
import time
from typing import Any, cast

from backend.app.execution import RequestResult

from .policy import RuntimePolicy


def _demux_exec_bytes(data: bytes) -> bytes:
    """Remove Docker's 8-byte stdout/stderr multiplex headers when tty=false."""

    if len(data) < 8 or data[0] not in {0, 1, 2}:
        return data
    output = bytearray()
    offset = 0
    while offset + 8 <= len(data) and data[offset] in {0, 1, 2}:
        size = int.from_bytes(data[offset + 4 : offset + 8], "big")
        end = offset + 8 + size
        if end > len(data):
            return data
        output.extend(data[offset + 8 : end])
        offset = end
    return bytes(output) if offset == len(data) else data


class DockerTaskExecutor:
    def __init__(self, client: Any, policy: RuntimePolicy) -> None:
        self.client = client
        self.policy = policy

    def run(self, payload: bytes, *, use_stdin: bool, timeout_seconds: int) -> RequestResult:
        container: Any | None = None
        result: RequestResult | None = None
        try:
            kwargs = self.policy.container_kwargs(use_stdin=use_stdin, timeout_seconds=timeout_seconds)
            if not use_stdin:
                environment = dict(cast(dict[str, str], kwargs["environment"]))
                environment["TASK_PAYLOAD"] = payload.decode("utf-8")
                kwargs["environment"] = environment
            container = self.client.containers.run(**kwargs)
            try:
                if use_stdin:
                    exec_id = self.client.api.exec_create(
                        container.id,
                        ["python", "-m", "worker.app.task_runner"],
                        stdin=True,
                        tty=False,
                    )["Id"]
                    stream = self.client.api.exec_start(exec_id, tty=False, stream=False, socket=True)
                    raw_socket = getattr(stream, "_sock", stream)
                    raw_socket.settimeout(timeout_seconds + self.policy.timeout_grace_seconds)
                    raw_socket.sendall(payload + b"\n")
                    chunks: list[bytes] = []
                    deadline = time.monotonic() + timeout_seconds + self.policy.timeout_grace_seconds
                    while time.monotonic() < deadline:
                        chunk = raw_socket.recv(64 * 1024)
                        if not chunk:
                            break
                        chunks.append(bytes(chunk))
                        if b"task-result-v1" in b"".join(chunks):
                            break
                    logs = _demux_exec_bytes(b"".join(chunks))
                    try:
                        stream.close()
                    except OSError:
                        pass
                    exec_info: dict[str, Any] = {}
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        exec_info = self.client.api.exec_inspect(exec_id)
                        if not exec_info.get("Running"):
                            break
                        time.sleep(0.05)
                    wait_result = {"StatusCode": int(exec_info.get("ExitCode", 0))}
                else:
                    wait_result = container.wait(timeout=timeout_seconds + self.policy.timeout_grace_seconds)
                    logs = container.logs(stdout=True, stderr=True)
            except Exception as exc:  # noqa: BLE001 - Docker SDK exception types vary by daemon/API version.
                if "Timeout" in type(exc).__name__:
                    try:
                        container.kill()
                    except Exception as kill_exc:  # noqa: BLE001
                        return RequestResult("infra_error", "runtime_cleanup_failed", {"error": type(kill_exc).__name__})
                    return RequestResult("timeout", "request_timeout", {"error": "task timeout"})
                return RequestResult("infra_error", "runtime_container_error", {"error": type(exc).__name__})
            if int(wait_result.get("StatusCode", 1)) != 0:
                return RequestResult("infra_error", "task_container_exit", {"error": "nonzero exit"})
            lines = [line.strip() for line in bytes(logs).splitlines() if line.strip()]
            if not lines:
                return RequestResult("infra_error", "runtime_protocol_error", {"error": "empty task result"})
            envelope = json.loads(lines[-1].decode("utf-8"))
            if envelope.get("protocol_version") != "task-result-v1":
                return RequestResult("infra_error", "runtime_protocol_error", {"error": "unsupported result"})
            status = envelope.get("status")
            if status not in {"passed", "failed", "timeout", "infra_error"} or not isinstance(envelope.get("response"), dict):
                return RequestResult("infra_error", "runtime_protocol_error", {"error": "invalid result"})
            result = RequestResult(status, envelope.get("error_code"), envelope["response"])
        except (OSError, RuntimeError, TypeError, ValueError, json.JSONDecodeError) as exc:
            result = RequestResult("infra_error", "runtime_container_start_failed", {"error": type(exc).__name__})
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:  # noqa: BLE001 - failed cleanup is never a success.
                    result = RequestResult("infra_error", "runtime_cleanup_failed", {"error": "cleanup failed"})
        return result or RequestResult("infra_error", "runtime_container_start_failed", {"error": "no result"})
