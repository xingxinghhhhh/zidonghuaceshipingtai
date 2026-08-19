"""Shared, fail-closed primitives for the N7 backup and restore tools."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import boto3
from botocore.config import Config
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import create_engine, text

MANIFEST_VERSION = "backup-manifest-v1"
DUMP_AAD = b"testops:n7:postgres-dump:v1"
NONCE_BYTES = 12
OBJECT_PREFIX = "objects"
HEX64 = re.compile(r"^[0-9a-f]{64}$")


class N7Error(RuntimeError):
    """A recoverable N7 validation or operational failure."""


@dataclass(frozen=True)
class ObjectRecord:
    object_key: str
    sha256: str
    byte_size: int
    content_type: str
    backup_path: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "object_key": self.object_key,
            "sha256": self.sha256,
            "byte_size": self.byte_size,
            "content_type": self.content_type,
            "backup_path": self.backup_path,
        }


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def derive_key(raw: str, *, name: str) -> bytes:
    if not raw:
        raise N7Error(f"{name} is required")
    try:
        decoded = base64.urlsafe_b64decode(raw.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        decoded = b""
    return decoded if len(decoded) == 32 else hashlib.sha256(raw.encode("utf-8")).digest()


def key_fingerprint(raw: str, *, name: str) -> str:
    return sha256_bytes(derive_key(raw, name=name))


def encrypt_dump(dump: bytes, raw_key: str) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(derive_key(raw_key, name="N7_BACKUP_ENCRYPTION_KEY")).encrypt(nonce, dump, DUMP_AAD)


def decrypt_dump(encrypted: bytes, raw_key: str) -> bytes:
    if len(encrypted) <= NONCE_BYTES:
        raise N7Error("encrypted PostgreSQL dump is truncated")
    nonce = encrypted[:NONCE_BYTES]
    ciphertext = encrypted[NONCE_BYTES:]
    try:
        return AESGCM(derive_key(raw_key, name="N7_BACKUP_ENCRYPTION_KEY")).decrypt(nonce, ciphertext, DUMP_AAD)
    except Exception as exc:
        raise N7Error("PostgreSQL dump decryption failed") from exc


def validate_relative_path(value: str) -> str:
    if not value or "\\" in value or ":" in value:
        raise N7Error("invalid backup relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise N7Error("backup path escapes package root")
    return path.as_posix()


def object_backup_path(object_key: str) -> str:
    validate_relative_path(object_key)
    # Preserve the original object_key in the inventory, but use a bounded
    # package path so Windows MAX_PATH cannot make a valid artifact unbackupable.
    return f"{OBJECT_PREFIX}/{sha256_bytes(object_key.encode('utf-8'))}.blob"


def write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_bytes(content)
    temporary.replace(path)


def write_json(path: Path, value: Any) -> bytes:
    content = canonical_json_bytes(value)
    write_bytes(path, content)
    return content


def source_git_sha(repo_root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True, text=True, check=True
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return result.stdout.strip() or "unknown"


def database_artifacts(database_url: str) -> dict[str, ObjectRecord]:
    try:
        engine = create_engine(database_url, future=True)
        with engine.connect() as connection:
            rows = connection.execute(
                text("SELECT object_key, sha256, byte_size, content_type FROM artifacts ORDER BY object_key")
            ).mappings()
            records = {
                str(row["object_key"]): ObjectRecord(
                    object_key=str(row["object_key"]),
                    sha256=str(row["sha256"]),
                    byte_size=int(row["byte_size"]),
                    content_type=str(row["content_type"]),
                    backup_path=object_backup_path(str(row["object_key"])),
                )
                for row in rows
            }
        engine.dispose()
        return records
    except Exception as exc:
        raise N7Error("could not read PostgreSQL Artifact metadata") from exc


def database_summary(database_url: str) -> dict[str, int]:
    tables = ("projects", "users", "project_members", "environments", "test_cases", "test_plans", "plan_runs", "test_runs", "test_attempts", "artifacts", "audit_events")
    try:
        engine = create_engine(database_url, future=True)
        with engine.connect() as connection:
            result = {
                table: int(connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())
                for table in tables
            }
        engine.dispose()
        return result
    except Exception as exc:
        raise N7Error("could not read PostgreSQL restore summary") from exc


def secret_fingerprint(database_url: str, secret_master_key: str) -> int:
    """Decrypt every stored EnvironmentSecret without returning plaintext."""
    import base64 as _base64

    key = derive_key(secret_master_key, name="SECRET_MASTER_KEY")
    try:
        engine = create_engine(database_url, future=True)
        with engine.connect() as connection:
            rows = connection.execute(
                text("SELECT environment_id, name, ciphertext, nonce, key_version FROM environment_secrets")
            ).mappings()
            count = 0
            for row in rows:
                if str(row["key_version"]) != "local-v1":
                    raise N7Error("unsupported EnvironmentSecret key version")
                aad = f"testops:environment-secret:{row['environment_id']}:{row['name']}".encode()
                try:
                    AESGCM(key).decrypt(
                        _base64.urlsafe_b64decode(str(row["nonce"]).encode("ascii")),
                        _base64.urlsafe_b64decode(str(row["ciphertext"]).encode("ascii")),
                        aad,
                    )
                except Exception as exc:
                    raise N7Error("EnvironmentSecret decryption failed") from exc
                count += 1
        engine.dispose()
        return count
    except N7Error:
        raise
    except Exception as exc:
        raise N7Error("could not validate EnvironmentSecret rows") from exc


def revoke_restored_credentials(database_url: str) -> dict[str, int]:
    try:
        engine = create_engine(database_url, future=True)
        with engine.begin() as connection:
            sessions = int(connection.execute(text("UPDATE sessions SET revoked_at=CURRENT_TIMESTAMP WHERE revoked_at IS NULL")).rowcount or 0)
            ci_tokens = int(connection.execute(text("UPDATE ci_service_tokens SET revoked_at=CURRENT_TIMESTAMP WHERE revoked_at IS NULL")).rowcount or 0)
        engine.dispose()
        return {"sessions_revoked": sessions, "ci_tokens_revoked": ci_tokens}
    except Exception as exc:
        raise N7Error("could not invalidate restored credentials") from exc


def validate_manifest_shape(manifest: dict[str, Any]) -> None:
    required = {"manifest_version", "backup_id", "created_at", "source_git_sha", "schema_revision", "database", "object_store", "secret_key", "restore_policy", "integrity"}
    if set(manifest) < required or manifest.get("manifest_version") != MANIFEST_VERSION:
        raise N7Error("manifest does not match backup-manifest-v1")
    database = manifest["database"]
    object_store = manifest["object_store"]
    secret_key = manifest["secret_key"]
    policy = manifest["restore_policy"]
    if not isinstance(database, dict) or not isinstance(object_store, dict) or not isinstance(secret_key, dict) or not isinstance(policy, dict):
        raise N7Error("manifest sections have invalid types")
    if database.get("engine") != "postgresql" or database.get("dump_file") != "postgres.dump.enc":
        raise N7Error("manifest database section is invalid")
    if object_store.get("backend") != "minio" or object_store.get("inventory_file") != "objects.jsonl":
        raise N7Error("manifest object store section is invalid")
    for digest_key in ("dump_sha256", "inventory_sha256"):
        value = database.get(digest_key) if digest_key == "dump_sha256" else object_store.get(digest_key)
        if not isinstance(value, str) or not HEX64.fullmatch(value):
            raise N7Error(f"manifest {digest_key} is invalid")
    if secret_key.get("required") is not True or not isinstance(secret_key.get("key_fingerprint"), str) or not HEX64.fullmatch(secret_key["key_fingerprint"]):
        raise N7Error("manifest secret key boundary is invalid")
    if policy.get("invalidate_sessions") is not True or policy.get("revoke_ci_tokens") is not True or policy.get("require_worker_bearer_reinjection") is not True:
        raise N7Error("manifest restore policy is unsafe")


def verify_package(package: Path, *, backup_key: str | None = None, secret_key: str | None = None) -> dict[str, Any]:
    manifest_path = package / "manifest.json"
    sidecar_path = package / "manifest.sha256"
    if not manifest_path.is_file() or not sidecar_path.is_file():
        raise N7Error("manifest or manifest checksum is missing")
    manifest_bytes = manifest_path.read_bytes()
    expected_manifest_sha = sidecar_path.read_text(encoding="ascii").strip()
    if expected_manifest_sha != sha256_bytes(manifest_bytes):
        raise N7Error("manifest checksum mismatch")
    try:
        manifest = json.loads(manifest_bytes)
    except json.JSONDecodeError as exc:
        raise N7Error("manifest is not valid JSON") from exc
    if not isinstance(manifest, dict):
        raise N7Error("manifest root must be an object")
    validate_manifest_shape(manifest)
    database = manifest["database"]
    encrypted_dump = package / validate_relative_path(str(database["dump_file"]))
    if not encrypted_dump.is_file() or encrypted_dump.stat().st_size != int(database["dump_byte_size"]):
        raise N7Error("encrypted dump is missing or has the wrong size")
    if sha256_file(encrypted_dump) != database["dump_sha256"]:
        raise N7Error("encrypted dump checksum mismatch")
    inventory_path = package / validate_relative_path(str(manifest["object_store"]["inventory_file"]))
    if not inventory_path.is_file() or sha256_file(inventory_path) != manifest["object_store"]["inventory_sha256"]:
        raise N7Error("object inventory is missing or has the wrong checksum")
    records: list[dict[str, Any]] = []
    total_size = 0
    for line in inventory_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise N7Error("object inventory contains invalid JSON") from exc
        if not isinstance(record, dict):
            raise N7Error("object inventory record is invalid")
        for field in ("object_key", "sha256", "byte_size", "content_type", "backup_path"):
            if field not in record:
                raise N7Error(f"object inventory field is missing: {field}")
        if not HEX64.fullmatch(str(record["sha256"])) or int(record["byte_size"]) < 0:
            raise N7Error("object inventory hash or size is invalid")
        key = validate_relative_path(str(record["object_key"]))
        backup_path = validate_relative_path(str(record["backup_path"]))
        if backup_path != object_backup_path(key):
            raise N7Error("object backup path does not preserve object key")
        object_path = package / backup_path
        if not object_path.is_file() or object_path.stat().st_size != int(record["byte_size"]):
            raise N7Error(f"object is missing or has the wrong size: {key}")
        if sha256_file(object_path) != record["sha256"]:
            raise N7Error(f"object checksum mismatch: {key}")
        records.append(record)
        total_size += int(record["byte_size"])
    if len(records) != int(manifest["object_store"]["object_count"]):
        raise N7Error("object count mismatch")
    if total_size != int(manifest["object_store"]["total_byte_size"]):
        raise N7Error("object total byte size mismatch")
    if backup_key is not None:
        decrypt_dump(encrypted_dump.read_bytes(), backup_key)
    if secret_key is not None and key_fingerprint(secret_key, name="SECRET_MASTER_KEY") != manifest["secret_key"]["key_fingerprint"]:
        raise N7Error("SECRET_MASTER_KEY fingerprint mismatch")
    return {"manifest": manifest, "objects": records, "package": str(package), "encrypted_dump": encrypted_dump}


def compose_port(compose_cmd: list[str], service: str, container_port: int, *, cwd: Path) -> int:
    result = subprocess.run(
        [*compose_cmd, "port", service, str(container_port)], cwd=cwd, capture_output=True, text=True, check=True
    )
    match = re.search(r":(\d+)\s*$", result.stdout.strip())
    if match is None:
        raise N7Error(f"could not resolve mapped port for {service}")
    return int(match.group(1))


def run_checked(command: list[str], *, cwd: Path, input_bytes: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(command, cwd=cwd, input=input_bytes, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", b"") or b""
        raise N7Error(f"command failed: {command[0]} ({detail[-500:].decode(errors='replace')})") from exc
    return bytes(result.stdout)


def minio_client(endpoint_url: str, access_key: str, secret_key: str) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="us-east-1",
        config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 1, "mode": "standard"}),
    )


def list_minio_objects(client: Any, bucket: str) -> Iterable[tuple[str, bytes, str]]:
    try:
        pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket)
        for page in pages:
            for item in page.get("Contents", []):
                key = validate_relative_path(str(item["Key"]))
                response = client.get_object(Bucket=bucket, Key=key)
                content = bytes(response["Body"].read())
                content_type = str(response.get("ContentType") or "application/octet-stream")
                yield key, content, content_type
    except Exception as exc:
        raise N7Error("could not read MinIO objects") from exc
