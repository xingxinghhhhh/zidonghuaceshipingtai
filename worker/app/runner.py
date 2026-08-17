from dataclasses import dataclass


@dataclass(frozen=True)
class WorkerCapability:
    protocol_version: str = "worker-v1"
    executor_kind: str = "api"
    non_root: bool = True
    privileged: bool = False


def validate_capability(capability: WorkerCapability) -> None:
    if capability.protocol_version != "worker-v1":
        raise ValueError("unsupported worker protocol")
    if capability.privileged:
        raise ValueError("privileged worker is forbidden")
