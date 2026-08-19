from __future__ import annotations

import base64
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import create_engine, text

from scripts.n7_common import (
    N7Error,
    canonical_json_bytes,
    encrypt_dump,
    key_fingerprint,
    object_backup_path,
    revoke_restored_credentials,
    secret_fingerprint,
    sha256_bytes,
    validate_relative_path,
    verify_package,
)

BACKUP_KEY = "n7-backup-test-key"
SECRET_KEY = "n7-secret-test-key"


def _package(tmp_path: Path) -> Path:
    package = tmp_path / "backup"
    object_key = "projects/p/runs/r/result.json/" + "a" * 64
    backup_path = object_backup_path(object_key)
    objects = package / backup_path
    objects.parent.mkdir(parents=True)
    objects.write_bytes(b"artifact-content")
    inventory_record = {
        "object_key": object_key,
        "sha256": sha256_bytes(b"artifact-content"),
        "byte_size": len(b"artifact-content"),
        "content_type": "application/json",
        "backup_path": backup_path,
    }
    inventory = canonical_json_bytes(inventory_record)
    (package / "objects.jsonl").write_bytes(inventory)
    encrypted = encrypt_dump(b"logical dump with no plaintext secret", BACKUP_KEY)
    (package / "postgres.dump.enc").write_bytes(encrypted)
    manifest = {
        "manifest_version": "backup-manifest-v1",
        "backup_id": "n7-test",
        "created_at": "2026-01-01T00:00:00Z",
        "source_git_sha": "unknown",
        "schema_revision": "alembic_version:head",
        "database": {
            "engine": "postgresql",
            "version": "16",
            "dump_file": "postgres.dump.enc",
            "dump_sha256": sha256_bytes(encrypted),
            "dump_byte_size": len(encrypted),
            "encryption": {"algorithm": "AES-256-GCM", "nonce_bytes": 12, "aad": "testops:n7:postgres-dump:v1"},
        },
        "object_store": {
            "backend": "minio",
            "bucket": "testops-artifacts",
            "inventory_file": "objects.jsonl",
            "object_count": 1,
            "total_byte_size": len(b"artifact-content"),
            "inventory_sha256": sha256_bytes(inventory),
        },
        "secret_key": {"required": True, "key_version": "local-v1", "key_fingerprint": key_fingerprint(SECRET_KEY, name="SECRET_MASTER_KEY")},
        "restore_policy": {"invalidate_sessions": True, "revoke_ci_tokens": True, "require_worker_bearer_reinjection": True},
        "integrity": {"algorithm": "sha256"},
    }
    manifest_bytes = canonical_json_bytes(manifest)
    (package / "manifest.json").write_bytes(manifest_bytes)
    (package / "manifest.sha256").write_text(f"{sha256_bytes(manifest_bytes)}\n", encoding="ascii")
    return package


def test_valid_backup_package_and_wrong_key_fail_closed(tmp_path: Path) -> None:
    package = _package(tmp_path)
    result = verify_package(package, backup_key=BACKUP_KEY, secret_key=SECRET_KEY)
    assert result["manifest"]["manifest_version"] == "backup-manifest-v1"
    with pytest.raises(N7Error, match="decryption"):
        verify_package(package, backup_key="wrong-key", secret_key=SECRET_KEY)


def test_manifest_object_tamper_and_path_traversal_fail_closed(tmp_path: Path) -> None:
    package = _package(tmp_path)
    object_path = next(path for path in (package / "objects").rglob("*") if path.is_file())
    object_path.write_bytes(b"tampered")
    with pytest.raises(N7Error, match="checksum|wrong size"):
        verify_package(package, backup_key=BACKUP_KEY, secret_key=SECRET_KEY)
    with pytest.raises(N7Error):
        validate_relative_path("../outside")
    with pytest.raises(N7Error):
        validate_relative_path("C:/outside")


def test_manifest_does_not_contain_plaintext_secret(tmp_path: Path) -> None:
    package = _package(tmp_path)
    joined = b"".join(path.read_bytes() for path in package.rglob("*") if path.is_file() and path.name != "postgres.dump.enc")
    assert SECRET_KEY.encode() not in joined
    assert BACKUP_KEY.encode() not in joined


def test_restore_revokes_sessions_and_ci_tokens(tmp_path: Path) -> None:
    db_path = tmp_path / "restore.db"
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE sessions (id TEXT, revoked_at TEXT)"))
        connection.execute(text("CREATE TABLE ci_service_tokens (id TEXT, revoked_at TEXT)"))
        connection.execute(text("INSERT INTO sessions VALUES ('s1', NULL), ('s2', 'old')"))
        connection.execute(text("INSERT INTO ci_service_tokens VALUES ('c1', NULL)"))
    result = revoke_restored_credentials(f"sqlite:///{db_path}")
    assert result == {"sessions_revoked": 1, "ci_tokens_revoked": 1}


def test_secret_fingerprint_decrypts_only_with_external_key(tmp_path: Path) -> None:
    db_path = tmp_path / "secret.db"
    environment_id = "env-1"
    name = "api_token"
    value = b"secret-value"
    key = AESGCM(__import__("hashlib").sha256(SECRET_KEY.encode()).digest())
    nonce = b"0123456789ab"
    aad = f"testops:environment-secret:{environment_id}:{name}".encode()
    ciphertext = key.encrypt(nonce, value, aad)
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE environment_secrets (environment_id TEXT, name TEXT, ciphertext TEXT, nonce TEXT, key_version TEXT)"))
        connection.execute(
            text("INSERT INTO environment_secrets VALUES (:environment_id, :name, :ciphertext, :nonce, 'local-v1')"),
            {"environment_id": environment_id, "name": name, "ciphertext": base64.urlsafe_b64encode(ciphertext).decode(), "nonce": base64.urlsafe_b64encode(nonce).decode()},
        )
    assert secret_fingerprint(f"sqlite:///{db_path}", SECRET_KEY) == 1
    with pytest.raises(N7Error, match="decryption"):
        secret_fingerprint(f"sqlite:///{db_path}", "wrong")
