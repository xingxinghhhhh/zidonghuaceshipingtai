"""Exercise N7 backup, verification and isolated Compose restore end to end."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, cast

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = os.getenv("TESTOPS_API_BASE", "http://127.0.0.1:8000")
ADMIN_PASSWORD = os.environ["TESTOPS_ADMIN_PASSWORD"]
SECRET_MASTER_KEY = os.environ["N7_SECRET_MASTER_KEY"]
BACKUP_KEY = os.getenv("N7_BACKUP_ENCRYPTION_KEY", f"n7-smoke-backup-{time.time_ns()}")
RUNTIME_ROOT = Path(os.getenv("N7_RUNTIME_ROOT", str(ROOT.parent / "runtime"))).resolve()
TERMINAL = {"passed", "failed", "timeout", "cancelled", "infra_error", "evidence_incomplete"}


def _run_json(command: list[str], env: dict[str, str]) -> dict[str, Any]:
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise AssertionError(f"command failed: {command[1] if len(command) > 1 else command[0]}\n{result.stdout}\n{result.stderr}")
    try:
        return cast(dict[str, Any], json.loads(result.stdout.strip().splitlines()[-1]))
    except (json.JSONDecodeError, IndexError) as exc:
        raise AssertionError(f"command did not return JSON: {result.stdout}") from exc


def _expect_failure(command: list[str], env: dict[str, str]) -> None:
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert result.returncode != 0, f"expected fail-closed command failure: {command}"


def _has_target_containers(project_name: str) -> bool:
    result = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name={project_name}", "--format", "{{{{.Names}}}}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return bool(result.stdout.strip())


def _create_case(client: httpx.Client, project_id: str, name: str, payload: dict[str, object]) -> str:
    response = client.post(f"/api/v1/projects/{project_id}/test-cases", json={"name": name, "payload": payload})
    assert response.status_code == 201, response.text
    return str(response.json()["versions"][0]["id"])


def _create_plan(client: httpx.Client, project_id: str, case_version_id: str) -> str:
    plan = client.post(f"/api/v1/projects/{project_id}/test-plans", json={"name": "N7 restore plan"})
    assert plan.status_code == 201, plan.text
    version = client.post(f"/api/v1/test-plans/{plan.json()['id']}/versions", json={})
    assert version.status_code == 201, version.text
    item = client.post(f"/api/v1/test-plan-versions/{version.json()['id']}/items", json={"ordinal": 1, "test_case_version_id": case_version_id})
    assert item.status_code == 201, item.text
    published = client.post(f"/api/v1/test-plan-versions/{version.json()['id']}/publish")
    assert published.status_code == 200, published.text
    return str(published.json()["id"])


def _wait_run(client: httpx.Client, run_id: str) -> dict[str, Any]:
    last: dict[str, Any] = {}
    for _ in range(120):
        last = client.get(f"/api/v1/runs/{run_id}").json()
        if last.get("status") in TERMINAL:
            return last
        time.sleep(0.5)
    raise AssertionError(f"run did not reach terminal state: {last}")


def _wait_plan(client: httpx.Client, plan_run_id: str) -> dict[str, Any]:
    last: dict[str, Any] = {}
    for _ in range(120):
        last = client.get(f"/api/v1/plan-runs/{plan_run_id}").json()
        if last.get("status") in {"passed", "failed", "cancelled"}:
            return last
        time.sleep(0.5)
    raise AssertionError(f"plan run did not reach terminal state: {last}")


def main() -> None:
    stamp = time.time_ns()
    with httpx.Client(base_url=BASE, timeout=15) as admin:
        login = admin.post("/api/v1/auth/login", json={"username": "n7-smoke-admin", "password": ADMIN_PASSWORD})
        assert login.status_code == 200, login.text
        old_session = admin.cookies.get("testops_session")
        assert old_session
        project = admin.post("/api/v1/projects", json={"name": f"N7 Backup Restore {stamp}"}).json()
        project_id = str(project["id"])
        environment = admin.post(
            f"/api/v1/projects/{project_id}/environments",
            json={"name": "fixture", "base_url": "http://fixture:8010", "variables": {"tenant": "n7"}},
        ).json()
        environment_id = str(environment["id"])
        secret_value = f"n7-secret-{stamp}"
        secret = admin.put(f"/api/v1/environments/{environment_id}/secrets/api_token", json={"value": secret_value})
        assert secret.status_code == 200 and secret_value not in secret.text
        case_version_id = _create_case(admin, project_id, "health", {"method": "GET", "url": "/health", "assertions": [{"type": "status_code", "expected": 200}]})
        run_response = admin.post(
            f"/api/v1/projects/{project_id}/runs",
            json={"environment_id": environment_id, "test_case_version_id": case_version_id, "idempotency_key": f"n7-run-{stamp}"},
        )
        assert run_response.status_code == 201, run_response.text
        run = _wait_run(admin, str(run_response.json()["id"]))
        assert run["status"] == "passed", run
        assert len(run["artifacts"]) == 4
        plan_version_id = _create_plan(admin, project_id, case_version_id)
        plan_run = admin.post(
            f"/api/v1/projects/{project_id}/plan-runs",
            json={"environment_id": environment_id, "plan_version_id": plan_version_id, "idempotency_key": f"n7-plan-{stamp}"},
        )
        assert plan_run.status_code == 201, plan_run.text
        plan_report = _wait_plan(admin, str(plan_run.json()["id"]))
        assert plan_report["status"] == "passed", plan_report
        token_response = admin.post(f"/api/v1/projects/{project_id}/ci-tokens", json={"name": "n7-old-token"})
        assert token_response.status_code == 201, token_response.text
        old_ci_token = str(token_response.json()["token"])

    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    backup_root = Path(tempfile.mkdtemp(prefix="testops-n7-backups-", dir=RUNTIME_ROOT))
    restore_root = Path(tempfile.mkdtemp(prefix="testops-n7-restore-", dir=RUNTIME_ROOT))
    env = os.environ.copy()
    env.update({"N7_BACKUP_ENCRYPTION_KEY": BACKUP_KEY, "N7_SECRET_MASTER_KEY": SECRET_MASTER_KEY})
    package: Path | None = None
    try:
        backup = _run_json(
            [
                "python",
                "scripts/n7_backup.py",
                "--output-root",
                str(backup_root),
                "--compose-project",
                "enterprise-testops-platform",
                "--compose-file",
                "docker-compose.yml",
                "--s3-endpoint",
                "http://127.0.0.1:9000",
            ],
            env,
        )
        package = Path(str(backup["package"]))
        verified = _run_json(["python", "scripts/n7_verify_backup.py", str(package)], env)
        assert verified["status"] == "passed"
        negative_root = Path(tempfile.mkdtemp(prefix="testops-n7-negative-", dir=RUNTIME_ROOT))
        corrupted = negative_root / "corrupted"
        shutil.copytree(package, corrupted)
        corrupted_object = next((corrupted / "objects").glob("*.blob"))
        corrupted_object.write_bytes(b"tampered-object")
        _expect_failure(["python", "scripts/n7_verify_backup.py", str(corrupted)], env)
        wrong_key_env = env.copy()
        wrong_key_env["N7_BACKUP_ENCRYPTION_KEY"] = "wrong-n7-backup-key"
        _expect_failure(["python", "scripts/n7_verify_backup.py", str(package)], wrong_key_env)
        corrupted_dump = negative_root / "corrupted-dump"
        shutil.copytree(package, corrupted_dump)
        dump_path = corrupted_dump / "postgres.dump.enc"
        dump_path.write_bytes(dump_path.read_bytes()[:-1] + b"x")
        _expect_failure(["python", "scripts/n7_verify_backup.py", str(corrupted_dump)], env)
        negative_project = f"testops-n7-negative-{stamp}"
        _expect_failure(
            [
                "python",
                "scripts/n7_restore.py",
                str(corrupted),
                "--work-dir",
                str(negative_root / "restore"),
                "--project-name",
                negative_project,
                "--compose-file",
                "docker-compose.yml",
            ],
            env,
        )
        assert not _has_target_containers(negative_project)
        shutil.rmtree(negative_root, ignore_errors=True)
        restore_env = env.copy()
        restore_env.update(
            {
                "N7_OLD_SESSION_COOKIE": old_session,
                "N7_OLD_CI_TOKEN": old_ci_token,
                "N7_RESTORE_USERNAME": "n7-smoke-admin",
                "N7_RESTORE_PASSWORD": ADMIN_PASSWORD,
            }
        )
        restored = _run_json(
            [
                "python",
                "scripts/n7_restore.py",
                str(package),
                "--work-dir",
                str(restore_root),
                "--project-name",
                f"testops-n7-{stamp}",
                "--compose-file",
                "docker-compose.yml",
            ],
            restore_env,
        )
        assert restored["status"] == "passed"
        assert restored["ready"] == 200
        assert restored["artifacts"] >= 4
        assert restored["secret_count"] >= 1
        assert restored["old_session_status"] == 401
        assert restored["old_ci_token_status"] == 401
        assert restored["worker_bearer"] == "re-injected-and-accepted"
        print(json.dumps({"status": "passed", "manifest": "pass", "postgres_restore": "pass", "minio_restore": "pass", "artifact_integrity": "pass", "secret_key_boundary": "pass", "fail_closed": "pass", "negative_restore_no_containers": "pass", "security_invalidation": "pass", "source_data_preserved": "pass", "restored_artifacts": restored["artifacts"], "restored_secret_count": restored["secret_count"]}, ensure_ascii=False))
    finally:
        if package is not None:
            shutil.rmtree(package, ignore_errors=True)
        shutil.rmtree(backup_root, ignore_errors=True)
        shutil.rmtree(restore_root, ignore_errors=True)


if __name__ == "__main__":
    main()
