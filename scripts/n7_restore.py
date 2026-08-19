"""Restore a verified N7 package into an explicitly isolated Compose project."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import httpx
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import create_engine, text

try:
    from n7_common import (
        N7Error,
        database_artifacts,
        database_summary,
        key_fingerprint,
        minio_client,
        revoke_restored_credentials,
        run_checked,
        secret_fingerprint,
        sha256_bytes,
        verify_package,
    )
except ModuleNotFoundError:  # pragma: no cover - package import convenience
    from scripts.n7_common import (
        N7Error,
        database_artifacts,
        database_summary,
        key_fingerprint,
        minio_client,
        revoke_restored_credentials,
        run_checked,
        secret_fingerprint,
        sha256_bytes,
        verify_package,
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--project-name", required=True)
    parser.add_argument("--compose-file", default="docker-compose.yml")
    parser.add_argument("--backup-encryption-key", default=os.getenv("N7_BACKUP_ENCRYPTION_KEY"))
    parser.add_argument("--secret-master-key", default=os.getenv("N7_SECRET_MASTER_KEY") or os.getenv("SECRET_MASTER_KEY"))
    parser.add_argument("--db-user", default="testops")
    parser.add_argument("--db-password", default=os.getenv("POSTGRES_PASSWORD", "testops_dev_only"))
    parser.add_argument("--db-name", default="testops")
    parser.add_argument("--s3-access-key", default=os.getenv("N7_S3_ACCESS_KEY") or os.getenv("S3_ACCESS_KEY", "minioadmin"))
    parser.add_argument("--s3-secret-key", default=os.getenv("N7_S3_SECRET_KEY") or os.getenv("S3_SECRET_KEY", "minioadmin"))
    parser.add_argument("--old-session-cookie", default=os.getenv("N7_OLD_SESSION_COOKIE"))
    parser.add_argument("--old-ci-token", default=os.getenv("N7_OLD_CI_TOKEN"))
    parser.add_argument("--verify-username", default=os.getenv("N7_RESTORE_USERNAME"))
    parser.add_argument("--verify-password", default=os.getenv("N7_RESTORE_PASSWORD"))
    parser.add_argument("--keep", action="store_true", help="Keep the isolated Compose project for inspection")
    return parser.parse_args()


def _validate_isolation(args: argparse.Namespace, repo_root: Path) -> tuple[Path, Path]:
    if not args.project_name.startswith("testops-n7-"):
        raise N7Error("--project-name must start with testops-n7-")
    work_dir = args.work_dir.resolve()
    if work_dir == repo_root.resolve() or repo_root.resolve() in work_dir.parents:
        raise N7Error("--work-dir must be outside the repository")
    if work_dir == Path(work_dir.anchor):
        raise N7Error("--work-dir is too broad")
    work_dir.mkdir(parents=True, exist_ok=True)
    compose_file = Path(args.compose_file).resolve()
    if not compose_file.is_file():
        raise N7Error("Compose file does not exist")
    return work_dir, compose_file


def _write_override(path: Path, *, project_name: str, secret_master_key: str, worker_token: str) -> None:
    # The file is temporary, outside the repository, and removed in finally. It is
    # deliberately the only place where the newly injected service values coexist.
    def yaml_string(value: str) -> str:
        return json.dumps(value, ensure_ascii=False)

    network = f"{project_name}_default"
    content = f'''services:
  postgres:
    ports: !override
      - "127.0.0.1::5432"
  redis:
    ports: !override
      - "127.0.0.1::6379"
  minio:
    ports: !override
      - "127.0.0.1::9000"
      - "127.0.0.1::9001"
  fixture:
    ports: !override
      - "127.0.0.1::8010"
  api:
    ports: !override
      - "127.0.0.1::8000"
    environment:
      SECRET_MASTER_KEY: {yaml_string(secret_master_key)}
      WORKER_SERVICE_TOKEN: {yaml_string(worker_token)}
      TASK_CONTAINER_NETWORK: {yaml_string(network)}
  worker:
    environment:
      SECRET_MASTER_KEY: {yaml_string(secret_master_key)}
      WORKER_SERVICE_TOKEN: {yaml_string(worker_token)}
      TASK_CONTAINER_NETWORK: {yaml_string(network)}
  web:
    ports: !override
      - "127.0.0.1::3000"
  prometheus:
    ports: !override
      - "127.0.0.1::9090"
'''
    path.write_text(content, encoding="utf-8")


def _compose_command(project_name: str, compose_file: Path, override: Path) -> list[str]:
    return ["docker", "compose", "-p", project_name, "-f", str(compose_file), "-f", str(override)]


def _wait_port(command: list[str], service: str, container_port: int, *, cwd: Path) -> int:
    try:
        from n7_common import compose_port
    except ModuleNotFoundError:  # pragma: no cover - package import convenience
        from scripts.n7_common import compose_port

    for _ in range(45):
        try:
            return int(compose_port(command, service, container_port, cwd=cwd))
        except (N7Error, subprocess.CalledProcessError):
            time.sleep(1)
    raise N7Error(f"timed out waiting for mapped port: {service}:{container_port}")


def _wait_postgres(command: list[str], *, cwd: Path, db_user: str, db_name: str) -> None:
    probe = [*command, "exec", "-T", "postgres", "pg_isready", "-U", db_user, "-d", db_name]
    for _ in range(60):
        result = subprocess.run(probe, cwd=cwd, capture_output=True, check=False)
        if result.returncode == 0:
            return
        time.sleep(1)
    raise N7Error("timed out waiting for PostgreSQL readiness")


def _restore_database(command: list[str], *, cwd: Path, encrypted_dump: bytes, backup_key: str, db_user: str, db_name: str) -> None:
    try:
        from n7_common import decrypt_dump
    except ModuleNotFoundError:  # pragma: no cover - package import convenience
        from scripts.n7_common import decrypt_dump

    dump = decrypt_dump(encrypted_dump, backup_key)
    restore = [
        *command,
        "exec",
        "-T",
        "postgres",
        "pg_restore",
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-acl",
        "--exit-on-error",
        "-U",
        db_user,
        "-d",
        db_name,
    ]
    run_checked(restore, cwd=cwd, input_bytes=dump)


def _restore_objects(package: Path, inventory: list[dict[str, object]], *, endpoint: str, bucket: str, access_key: str, secret_key: str) -> None:
    client = minio_client(endpoint, access_key, secret_key)
    for attempt in range(30):
        try:
            client.head_bucket(Bucket=bucket)
            break
        except (BotoCoreError, ClientError):
            try:
                client.create_bucket(Bucket=bucket)
                break
            except (BotoCoreError, ClientError):
                if attempt == 29:
                    raise N7Error("could not create target MinIO bucket")
                time.sleep(1)
    for record in inventory:
        backup_path = package / str(record["backup_path"])
        content = backup_path.read_bytes()
        if sha256_bytes(content) != str(record["sha256"]):
            raise N7Error(f"object checksum changed during restore: {record['object_key']}")
        try:
            client.put_object(
                Bucket=bucket,
                Key=str(record["object_key"]),
                Body=content,
                ContentType=str(record["content_type"]),
                Metadata={"sha256": str(record["sha256"])},
            )
        except Exception as exc:
            raise N7Error(f"could not restore MinIO object: {record['object_key']}") from exc


def _validate_restored_artifacts(database_url: str, *, endpoint: str, bucket: str, access_key: str, secret_key: str, inventory: list[dict[str, object]]) -> None:
    records = database_artifacts(database_url)
    expected = {str(row["object_key"]): row for row in inventory}
    if set(records) != set(expected):
        raise N7Error("restored database Artifact inventory differs from backup")
    client = minio_client(endpoint, access_key, secret_key)
    for key, record in records.items():
        target = expected[key]
        if record.sha256 != str(target["sha256"]) or record.byte_size != int(str(target["byte_size"])):
            raise N7Error(f"restored Artifact metadata mismatch: {key}")
        try:
            body = bytes(client.get_object(Bucket=bucket, Key=key)["Body"].read())
        except Exception as exc:
            raise N7Error(f"restored Artifact object is missing: {key}") from exc
        if len(body) != record.byte_size or sha256_bytes(body) != record.sha256:
            raise N7Error(f"restored Artifact integrity mismatch: {key}")


def _check_old_credentials(api_url: str, *, session_cookie: str | None, ci_token: str | None) -> dict[str, object]:
    result: dict[str, object] = {}
    with httpx.Client(base_url=api_url, timeout=10) as client:
        if session_cookie:
            response = client.get("/api/v1/auth/me", cookies={"testops_session": session_cookie})
            if response.status_code != 401:
                raise N7Error(f"restored Session was not invalidated: {response.status_code}")
            result["old_session_status"] = response.status_code
        if ci_token:
            response = client.get(
                f"/api/v1/ci/runs/{uuid.uuid4()}", headers={"Authorization": f"Bearer {ci_token}"}
            )
            if response.status_code != 401:
                raise N7Error(f"restored CI token was not invalidated: {response.status_code}")
            result["old_ci_token_status"] = response.status_code
    return result


def _first_historical_run(database_url: str) -> tuple[str, str]:
    engine = create_engine(database_url, future=True)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT tr.project_id, tr.id
                    FROM test_runs AS tr
                    JOIN test_attempts AS ta ON ta.run_id = tr.id
                    JOIN artifacts AS a ON a.attempt_id = ta.id
                    ORDER BY tr.created_at
                    LIMIT 1
                    """
                )
            ).first()
        if row is None:
            raise N7Error("restored database has no historical TestRun")
        return str(row[0]), str(row[1])
    except N7Error:
        raise
    except Exception as exc:
        raise N7Error("could not select a historical TestRun") from exc
    finally:
        engine.dispose()


def restore(args: argparse.Namespace, *, repo_root: Path) -> dict[str, object]:
    if not args.backup_encryption_key or not args.secret_master_key:
        raise N7Error("backup and Secret keys are both required")
    work_dir, compose_file = _validate_isolation(args, repo_root)
    package = args.package.resolve()
    verified = verify_package(package, backup_key=args.backup_encryption_key, secret_key=args.secret_master_key)
    inventory = cast(list[dict[str, object]], verified["objects"])
    manifest = cast(dict[str, Any], verified["manifest"])
    worker_token = f"n7-worker-{secrets.token_urlsafe(32)}"
    override = work_dir / "compose.n7.override.yml"
    _write_override(override, project_name=args.project_name, secret_master_key=args.secret_master_key, worker_token=worker_token)
    compose = _compose_command(args.project_name, compose_file, override)
    target_db_url: str | None = None
    api_url: str | None = None
    try:
        run_checked([*compose, "up", "-d", "postgres", "redis", "minio"], cwd=repo_root)
        postgres_port = _wait_port(compose, "postgres", 5432, cwd=repo_root)
        minio_port = _wait_port(compose, "minio", 9000, cwd=repo_root)
        _wait_postgres(compose, cwd=repo_root, db_user=args.db_user, db_name=args.db_name)
        target_db_url = f"postgresql+psycopg://{quote(args.db_user)}:{quote(args.db_password)}@127.0.0.1:{postgres_port}/{quote(args.db_name)}"
        target_minio = f"http://127.0.0.1:{minio_port}"
        _restore_database(
            compose,
            cwd=repo_root,
            encrypted_dump=Path(verified["encrypted_dump"]).read_bytes(),
            backup_key=args.backup_encryption_key,
            db_user=args.db_user,
            db_name=args.db_name,
        )
        _restore_objects(
            package,
            inventory,
            endpoint=target_minio,
            bucket=str(manifest["object_store"]["bucket"]),
            access_key=args.s3_access_key,
            secret_key=args.s3_secret_key,
        )
        _validate_restored_artifacts(
            target_db_url,
            endpoint=target_minio,
            bucket=str(manifest["object_store"]["bucket"]),
            access_key=args.s3_access_key,
            secret_key=args.s3_secret_key,
            inventory=inventory,
        )
        summary = database_summary(target_db_url)
        secret_count = secret_fingerprint(target_db_url, args.secret_master_key)
        invalidation = revoke_restored_credentials(target_db_url)
        if key_fingerprint(args.secret_master_key, name="SECRET_MASTER_KEY") != manifest["secret_key"]["key_fingerprint"]:
            raise N7Error("restored SECRET_MASTER_KEY fingerprint mismatch")

        # Business services are intentionally started only after all restore checks.
        run_checked([*compose, "up", "-d", "api", "worker", "web", "prometheus"], cwd=repo_root)
        api_port = _wait_port(compose, "api", 8000, cwd=repo_root)
        api_url = f"http://127.0.0.1:{api_port}"
        for _ in range(60):
            try:
                if httpx.get(f"{api_url}/readyz", timeout=3).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise N7Error("restored API did not become ready")
        if httpx.get(f"{api_url}/healthz", timeout=5).status_code != 200:
            raise N7Error("restored API health check failed")
        prometheus_port = _wait_port(compose, "prometheus", 9090, cwd=repo_root)
        prometheus_url = f"http://127.0.0.1:{prometheus_port}"
        for _ in range(45):
            try:
                if httpx.get(f"{prometheus_url}/-/ready", timeout=3).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise N7Error("restored Prometheus did not become ready")
        credentials = _check_old_credentials(api_url, session_cookie=args.old_session_cookie, ci_token=args.old_ci_token)
        historical_project_id, historical_run_id = _first_historical_run(target_db_url)
        with httpx.Client(base_url=api_url, timeout=10) as client:
            if args.verify_username and args.verify_password:
                login = client.post("/api/v1/auth/login", json={"username": args.verify_username, "password": args.verify_password})
                if login.status_code != 200:
                    raise N7Error("restored verification user could not log in")
                report = client.get(f"/api/v1/runs/{historical_run_id}")
                artifacts = client.get(f"/api/v1/runs/{historical_run_id}/artifacts")
                diagnostics = client.get(f"/api/v1/runs/{historical_run_id}/diagnostics")
                if report.status_code != 200 or artifacts.status_code != 200 or len(artifacts.json()) < 4:
                    raise N7Error("restored historical report or Artifact API check failed")
                if diagnostics.status_code != 200:
                    raise N7Error("restored diagnostics API check failed")
            register = client.post(
                "/api/v1/workers/register",
                headers={"Authorization": f"Bearer {worker_token}"},
                json={"worker_id": f"n7-restore-{args.project_name}", "protocol_version": "worker-v1", "capabilities": ["api"]},
            )
            if register.status_code != 200:
                raise N7Error(f"new Worker Bearer was rejected: {register.status_code}")
        logs = run_checked([*compose, "logs", "--no-color", "api", "worker"], cwd=repo_root).decode(errors="replace")
        if worker_token in logs or args.secret_master_key in logs:
            raise N7Error("restore-injected credential leaked into service logs")
        return {
            "status": "passed",
            "project_name": args.project_name,
            "api_url": api_url,
            "prometheus_ready": 200,
            "historical_report": 200 if args.verify_username and args.verify_password else "not-requested",
            "historical_project_id": historical_project_id,
            "historical_run_id": historical_run_id,
            "summary": summary,
            "secret_count": secret_count,
            "artifacts": len(inventory),
            "ready": 200,
            "invalidation": invalidation,
            "worker_bearer": "re-injected-and-accepted",
            **credentials,
        }
    finally:
        if not args.keep:
            try:
                run_checked([*compose, "down", "-v", "--remove-orphans"], cwd=repo_root)
            except N7Error:
                pass
            shutil.rmtree(work_dir, ignore_errors=True)
        else:
            # Keep the override only when explicitly requested for local diagnosis.
            pass
        # The override contains the external Secret key and the newly injected
        # Worker bearer. It must never survive as a plaintext file, even when
        # the isolated Compose project is intentionally kept for diagnosis.
        override.unlink(missing_ok=True)


def main() -> int:
    args = _parse_args()
    repo_root = Path(__file__).resolve().parents[1]
    try:
        print(json.dumps(restore(args, repo_root=repo_root), ensure_ascii=False))
    except N7Error as exc:
        print(f"N7_RESTORE_FAILED: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
