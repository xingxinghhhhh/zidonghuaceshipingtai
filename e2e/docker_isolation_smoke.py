"""Inspect a real task container's security and resource boundary."""

import json

import docker

from backend.app.config import get_settings

settings = get_settings()
client = docker.from_env()
container = None
try:
    container = client.containers.run(
        image=settings.task_image,
        command=["python", "-c", "import os; print(os.getuid()); print('socket=' + str(os.path.exists('/var/run/docker.sock')))"],
        user="10001:10001",
        network=settings.task_container_network,
        detach=True,
        remove=False,
        auto_remove=False,
        privileged=False,
        read_only=True,
        cap_drop=["ALL"],
        security_opt=["no-new-privileges:true"],
        nano_cpus=settings.task_cpu_limit,
        mem_limit=settings.task_memory_limit,
        pids_limit=settings.task_pids_limit,
        tmpfs={"/tmp": "size=16m,mode=1777"},
        labels={"com.enterprise.testops.isolation-smoke": "true"},
    )
    attrs = client.api.inspect_container(container.id)
    host_config = attrs["HostConfig"]
    config = attrs["Config"]
    mounts = attrs.get("Mounts", [])
    assert config["User"] == "10001:10001"
    assert host_config["Privileged"] is False
    assert host_config["ReadonlyRootfs"] is True
    assert host_config["NanoCpus"] == settings.task_cpu_limit
    assert host_config["Memory"] == 256 * 1024 * 1024
    assert host_config["PidsLimit"] == settings.task_pids_limit
    assert host_config["CapDrop"] == ["ALL"]
    assert host_config["SecurityOpt"] == ["no-new-privileges:true"]
    assert mounts == []
    result = container.wait(timeout=10)
    output = container.logs().decode().splitlines()
    assert result["StatusCode"] == 0
    assert output[0] == "10001"
    assert output[1] == "socket=False"
    print(json.dumps({"status": "passed", "uid": output[0], "socket": output[1], "mounts": len(mounts), "privileged": host_config["Privileged"], "pids_limit": host_config["PidsLimit"]}))
finally:
    if container is not None:
        container.remove(force=True)
