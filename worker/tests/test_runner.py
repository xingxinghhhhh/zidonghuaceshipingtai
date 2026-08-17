import pytest

from worker.app.runner import WorkerCapability, validate_capability


def test_worker_default_is_non_root_and_unprivileged() -> None:
    capability = WorkerCapability()
    validate_capability(capability)
    assert capability.non_root is True


def test_privileged_worker_is_rejected() -> None:
    with pytest.raises(ValueError):
        validate_capability(WorkerCapability(privileged=True))
