from runtime.app.policy import RuntimePolicy


def test_policy_is_fixed_and_contains_no_host_mounts() -> None:
    policy = RuntimePolicy(
        image="worker@sha256:abc",
        allowed_images=frozenset({"worker@sha256:abc"}),
        network="runtime_net",
        cpu_limit=500,
        memory_limit="256m",
        pids_limit=64,
        timeout_grace_seconds=5,
        allowed_hosts="fixture",
        max_input_bytes=1024,
    )
    kwargs = policy.container_kwargs(use_stdin=True, timeout_seconds=10)
    assert kwargs["user"] == "10001:10001"
    assert kwargs["privileged"] is False
    assert kwargs["read_only"] is True
    assert kwargs["cap_drop"] == ["ALL"]
    assert "volumes" not in kwargs
    assert kwargs["security_opt"] == ["no-new-privileges:true"]
