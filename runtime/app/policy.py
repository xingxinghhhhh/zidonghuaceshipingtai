"""Server-side-only Docker policy for task containers."""

from __future__ import annotations

from dataclasses import dataclass

from backend.app.config import get_settings


@dataclass(frozen=True)
class RuntimePolicy:
    image: str
    allowed_images: frozenset[str]
    network: str
    cpu_limit: int
    memory_limit: str
    pids_limit: int
    timeout_grace_seconds: int
    allowed_hosts: str
    max_input_bytes: int

    @classmethod
    def from_settings(cls) -> RuntimePolicy:
        settings = get_settings()
        images = frozenset(item.strip() for item in settings.task_image_allowlist.split(",") if item.strip())
        if not images or settings.task_image not in images:
            raise ValueError("TASK_IMAGE must be present in TASK_IMAGE_ALLOWLIST")
        if not settings.task_runtime_network:
            raise ValueError("TASK_RUNTIME_NETWORK must be configured")
        return cls(
            image=settings.task_image,
            allowed_images=images,
            network=settings.task_runtime_network,
            cpu_limit=settings.task_cpu_limit,
            memory_limit=settings.task_memory_limit,
            pids_limit=settings.task_pids_limit,
            timeout_grace_seconds=settings.task_timeout_grace_seconds,
            allowed_hosts=settings.task_allowed_hosts,
            max_input_bytes=settings.task_runtime_max_input_bytes,
        )

    def container_kwargs(self, *, use_stdin: bool, timeout_seconds: int) -> dict[str, object]:
        return {
            "image": self.image,
            "command": ["sleep", str(max(1, timeout_seconds + self.timeout_grace_seconds + 2))] if use_stdin else ["python", "-m", "worker.app.task_runner"],
            "environment": {"TASK_ALLOWED_HOSTS": self.allowed_hosts},
            "user": "10001:10001",
            "network": self.network,
            "detach": True,
            "stdin_open": use_stdin,
            "remove": False,
            "auto_remove": False,
            "privileged": False,
            "read_only": True,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "nano_cpus": self.cpu_limit,
            "mem_limit": self.memory_limit,
            "pids_limit": self.pids_limit,
            "tmpfs": {"/tmp": "size=16m,mode=1777"},
            "labels": {
                "com.enterprise.testops.runtime": "task-runtime-v1",
                "com.enterprise.testops.task": "api-case-v2" if use_stdin else "api-case-v1",
            },
        }
