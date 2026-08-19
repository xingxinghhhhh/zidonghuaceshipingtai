"""Create an encrypted PostgreSQL + MinIO backup-manifest-v1 package."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import uuid
from pathlib import Path
from typing import Any, cast

try:
    from n7_common import (
        MANIFEST_VERSION,
        N7Error,
        canonical_json_bytes,
        database_artifacts,
        encrypt_dump,
        key_fingerprint,
        list_minio_objects,
        minio_client,
        object_backup_path,
        sha256_bytes,
        sha256_file,
        source_git_sha,
        utc_timestamp,
        write_bytes,
        write_json,
    )
except ModuleNotFoundError:  # pragma: no cover - package import convenience
    from scripts.n7_common import (
        MANIFEST_VERSION,
        N7Error,
        canonical_json_bytes,
        database_artifacts,
        encrypt_dump,
        key_fingerprint,
        list_minio_objects,
        minio_client,
        object_backup_path,
        sha256_bytes,
        sha256_file,
        source_git_sha,
        utc_timestamp,
        write_bytes,
        write_json,
    )


def _default_root(repo_root: Path) -> Path:
    return repo_root.parent / "runtime" / "testops-n7-backups"


def _pg_dump(args: argparse.Namespace, repo_root: Path) -> bytes:
    if args.pg_dump_command:
        command = shlex.split(args.pg_dump_command, posix=False)
    else:
        compose_file = Path(args.compose_file).resolve()
        command = [
            "docker",
            "compose",
            "-p",
            args.compose_project,
            "-f",
            str(compose_file),
            "exec",
            "-T",
            args.postgres_service,
            "pg_dump",
            "-Fc",
            "-U",
            args.db_user,
            "-d",
            args.db_name,
        ]
    try:
        return subprocess.run(command, cwd=repo_root, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        stderr = getattr(exc, "stderr", b"") or b""
        raise N7Error(f"pg_dump failed: {stderr[-500:].decode(errors='replace')}") from exc


def _compose_artifact_records(args: argparse.Namespace, repo_root: Path) -> dict[str, Any]:
    compose_file = Path(args.compose_file).resolve()
    command = [
        "docker",
        "compose",
        "-p",
        args.compose_project,
        "-f",
        str(compose_file),
        "exec",
        "-T",
        args.postgres_service,
        "psql",
        "-U",
        args.db_user,
        "-d",
        args.db_name,
        "-At",
        "-F",
        "\t",
        "-c",
        "SELECT object_key, sha256, byte_size, content_type FROM artifacts ORDER BY object_key",
    ]
    try:
        result = subprocess.run(command, cwd=repo_root, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        stderr = getattr(exc, "stderr", "") or ""
        raise N7Error(f"could not read Artifact metadata from Compose PostgreSQL: {stderr[-500:]}") from exc
    try:
        from n7_common import ObjectRecord, object_backup_path
    except ModuleNotFoundError:  # pragma: no cover - package import convenience
        from scripts.n7_common import ObjectRecord, object_backup_path

    records: dict[str, ObjectRecord] = {}
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != 4:
            raise N7Error("PostgreSQL Artifact metadata output is malformed")
        key, digest, size, content_type = fields
        records[key] = ObjectRecord(key, digest, int(size), content_type, object_backup_path(key))
    return records


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--backup-id", default=f"n7-{uuid.uuid4()}")
    parser.add_argument("--database-url", default=os.getenv("N7_DATABASE_URL") or os.getenv("DATABASE_URL"))
    parser.add_argument("--secret-master-key", default=os.getenv("N7_SECRET_MASTER_KEY") or os.getenv("SECRET_MASTER_KEY"))
    parser.add_argument("--backup-encryption-key", default=os.getenv("N7_BACKUP_ENCRYPTION_KEY"))
    parser.add_argument("--s3-endpoint", default=os.getenv("N7_S3_ENDPOINT_URL") or os.getenv("S3_ENDPOINT_URL", "http://127.0.0.1:9000"))
    parser.add_argument("--s3-bucket", default=os.getenv("N7_S3_BUCKET") or os.getenv("S3_BUCKET", "testops-artifacts"))
    parser.add_argument("--s3-access-key", default=os.getenv("N7_S3_ACCESS_KEY") or os.getenv("S3_ACCESS_KEY", "minioadmin"))
    parser.add_argument("--s3-secret-key", default=os.getenv("N7_S3_SECRET_KEY") or os.getenv("S3_SECRET_KEY", "minioadmin"))
    parser.add_argument("--compose-file", default="docker-compose.yml")
    parser.add_argument("--compose-project", default="enterprise-testops-platform")
    parser.add_argument("--postgres-service", default="postgres")
    parser.add_argument("--db-user", default="testops")
    parser.add_argument("--db-name", default="testops")
    parser.add_argument("--pg-dump-command")
    return parser.parse_args()


def create_backup(args: argparse.Namespace, *, repo_root: Path) -> Path:
    if not args.secret_master_key:
        raise N7Error("--secret-master-key or N7_SECRET_MASTER_KEY is required")
    if not args.backup_encryption_key:
        raise N7Error("--backup-encryption-key or N7_BACKUP_ENCRYPTION_KEY is required")
    output_root = (args.output_root or _default_root(repo_root)).resolve()
    package = output_root / args.backup_id
    if repo_root.resolve() == package or repo_root.resolve() in package.parents:
        raise N7Error("backup output must be outside the repository")
    if package.exists():
        raise N7Error("backup package already exists")
    package.mkdir(parents=True, mode=0o700)
    try:
        dump = _pg_dump(args, repo_root)
        encrypted_dump = encrypt_dump(dump, args.backup_encryption_key)
        dump_path = package / "postgres.dump.enc"
        write_bytes(dump_path, encrypted_dump)

        if args.database_url:
            try:
                db_records = database_artifacts(args.database_url)
            except N7Error:
                db_records = _compose_artifact_records(args, repo_root)
        else:
            db_records = _compose_artifact_records(args, repo_root)
        client = minio_client(args.s3_endpoint, args.s3_access_key, args.s3_secret_key)
        client.head_bucket(Bucket=args.s3_bucket)
        object_records: list[dict[str, Any]] = []
        total_size = 0
        for object_key, content, content_type in list_minio_objects(client, args.s3_bucket):
            # The PostgreSQL Artifact table is the authoritative inventory. Do
            # not copy orphaned objects left by earlier disposable runs.
            if object_key not in db_records:
                continue
            expected = db_records[object_key]
            if expected.sha256 != sha256_bytes(content) or expected.byte_size != len(content):
                raise N7Error(f"MinIO object does not match database metadata: {object_key}")
            backup_path = object_backup_path(object_key)
            write_bytes(package / backup_path, content)
            record = {
                "object_key": object_key,
                "sha256": sha256_bytes(content),
                "byte_size": len(content),
                "content_type": content_type,
                "backup_path": backup_path,
            }
            object_records.append(record)
            total_size += len(content)
        missing = sorted(set(db_records) - {str(record["object_key"]) for record in object_records})
        if missing:
            raise N7Error(f"database Artifact objects are missing from MinIO: {missing[:3]}")

        inventory_bytes = b"".join(canonical_json_bytes(record) for record in object_records)
        inventory_path = package / "objects.jsonl"
        write_bytes(inventory_path, inventory_bytes)
        manifest: dict[str, Any] = {
            "manifest_version": MANIFEST_VERSION,
            "backup_id": args.backup_id,
            "created_at": utc_timestamp(),
            "source_git_sha": source_git_sha(repo_root),
            "schema_revision": "alembic_version:head",
            "database": {
                "engine": "postgresql",
                "version": "16",
                "dump_file": "postgres.dump.enc",
                "dump_sha256": sha256_file(dump_path),
                "dump_byte_size": dump_path.stat().st_size,
                "encryption": {"algorithm": "AES-256-GCM", "nonce_bytes": 12, "aad": "testops:n7:postgres-dump:v1"},
            },
            "object_store": {
                "backend": "minio",
                "bucket": args.s3_bucket,
                "inventory_file": "objects.jsonl",
                "object_count": len(object_records),
                "total_byte_size": total_size,
                "inventory_sha256": sha256_file(inventory_path),
            },
            "secret_key": {
                "required": True,
                "key_version": "local-v1",
                "key_fingerprint": key_fingerprint(args.secret_master_key, name="SECRET_MASTER_KEY"),
            },
            "restore_policy": {
                "invalidate_sessions": True,
                "revoke_ci_tokens": True,
                "require_worker_bearer_reinjection": True,
            },
            "integrity": {"algorithm": "sha256"},
        }
        manifest_bytes = write_json(package / "manifest.json", manifest)
        write_bytes(package / "manifest.sha256", f"{sha256_bytes(manifest_bytes)}\n".encode("ascii"))
        return cast(Path, package)
    except Exception:
        # Never leave a partial package that could be mistaken for a valid backup.
        for path in sorted(package.rglob("*"), reverse=True):
            if path.is_file() or path.is_symlink():
                path.unlink(missing_ok=True)
            elif path.is_dir():
                path.rmdir()
        package.rmdir()
        raise


def main() -> int:
    args = _parse_args()
    repo_root = Path(__file__).resolve().parents[1]
    try:
        package = create_backup(args, repo_root=repo_root)
    except N7Error as exc:
        print(f"N7_BACKUP_FAILED: {exc}")
        return 2
    print(json.dumps({"status": "passed", "package": str(package), "manifest": str(package / "manifest.json")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
