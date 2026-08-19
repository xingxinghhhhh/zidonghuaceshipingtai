"""Create a secret-free, hash-addressed private release manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from backend.app.release import (
        RELEASE_CONFIG_VERSION,
        ReleaseConfigError,
        validate_release_settings,
    )
except ModuleNotFoundError:  # pragma: no cover - package import convenience
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend.app.release import (
        RELEASE_CONFIG_VERSION,
        ReleaseConfigError,
        validate_release_settings,
    )


MANIFEST_VERSION = "release-manifest-v1"


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compose-file", action="append", required=True)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--project-name")
    parser.add_argument("--image", action="append", default=[])
    parser.add_argument("--alembic-head", required=True)
    return parser.parse_args()


def _run(command: list[str], *, cwd: Path) -> bytes:
    result = subprocess.run(command, cwd=cwd, capture_output=True, check=False)
    if result.returncode != 0:
        raise RuntimeError("release manifest command failed")
    return result.stdout


def _compose_config_hash(args: argparse.Namespace, *, cwd: Path) -> str:
    command = ["docker", "compose"]
    if args.project_name:
        command.extend(["-p", args.project_name])
    if args.env_file:
        command.extend(["--env-file", str(args.env_file.resolve())])
    for compose_file in args.compose_file:
        command.extend(["-f", str(Path(compose_file).resolve())])
    rendered = _run([*command, "config"], cwd=cwd)
    return hashlib.sha256(rendered).hexdigest()


def _git_sha(*, cwd: Path) -> str:
    return _run(["git", "rev-parse", "HEAD"], cwd=cwd).decode().strip()


def _assert_output_is_external(output: Path, *, repo_root: Path) -> None:
    resolved = output.resolve()
    if resolved == repo_root.resolve() or repo_root.resolve() in resolved.parents:
        raise RuntimeError("release manifest must be written outside the repository")
    resolved.parent.mkdir(parents=True, exist_ok=True)


def main() -> int:
    args = _args()
    repo_root = Path(__file__).resolve().parents[1]
    try:
        validate_release_settings()
        _assert_output_is_external(args.output, repo_root=repo_root)
        manifest: dict[str, Any] = {
            "manifest_version": MANIFEST_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_git_sha": _git_sha(cwd=repo_root),
            "compose_files": [str(Path(value).resolve()) for value in args.compose_file],
            "compose_config_sha256": _compose_config_hash(args, cwd=repo_root),
            "alembic_head": args.alembic_head,
            "config_contract_version": RELEASE_CONFIG_VERSION,
            "app_env": "release",
            "execution_mode": "celery",
            "images": sorted(set(args.image)),
            "runtime_protocol_version": "task-runtime-v1",
            "runtime_image": "enterprise-testops-platform-task-runtime",
            "runtime_image_digest": os.environ.get("TASK_RUNTIME_IMAGE_DIGEST", "not-recorded"),
            "task_image": os.environ.get("TASK_IMAGE", "not-recorded"),
            "task_image_digest": os.environ.get("TASK_IMAGE_DIGEST", "not-recorded"),
            "runtime_socket_holder": "task-runtime",
            "runtime_network": os.environ.get("TASK_RUNTIME_NETWORK", "not-recorded"),
            "worker_socket": False,
            "task_container_socket": False,
            "runtime_policy_hash": hashlib.sha256(json.dumps({
                "user": "10001:10001",
                "privileged": False,
                "read_only": True,
                "cap_drop": ["ALL"],
                "network": os.environ.get("TASK_RUNTIME_NETWORK", "not-recorded"),
            }, sort_keys=True).encode()).hexdigest(),
            "runtime_service_token_name": "TASK_RUNTIME_SERVICE_TOKEN",
            "secret_status": {
                "externally_injected": True,
                "recorded_names_only": [
                    "DATABASE_URL",
                    "S3_ACCESS_KEY",
                    "S3_SECRET_KEY",
                    "SECRET_MASTER_KEY",
                    "WORKER_SERVICE_TOKEN",
                    "OIDC_CLIENT_SECRET",
                    "TASK_RUNTIME_SERVICE_TOKEN",
                ],
            },
            "deployment_constraints": {
                "docker_socket_runtime_only": True,
                "private_compose_only": True,
                "no_real_customer_data": True,
                "no_production_credentials_in_repository": True,
            },
        }
        serialized = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        args.output.resolve().write_text(serialized, encoding="utf-8")
    except (ReleaseConfigError, RuntimeError, OSError) as exc:
        print(f"RELEASE_MANIFEST_FAILED: {exc}")
        return 2
    print(json.dumps({"status": "passed", "manifest": str(args.output.resolve())}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
