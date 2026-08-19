# N7 backup-manifest-v1

N7 establishes a one-shot, verifiable backup package for the local private Compose PoC. It is an operator tool, not an application API or scheduler.

## Package layout

```text
<backup-root>/<backup-id>/
├── manifest.json
├── manifest.sha256
├── postgres.dump.enc
├── objects.jsonl
└── objects/<original MinIO object key>
```

`postgres.dump.enc` is a PostgreSQL custom-format logical dump encrypted with AES-256-GCM using `N7_BACKUP_ENCRYPTION_KEY`. The encryption key is external to the package. The package never contains `SECRET_MASTER_KEY`, passwords, Session tokens, CI tokens, Worker Bearer values, or request bodies.

`objects.jsonl` contains one canonical JSON record per MinIO object:

```json
{"object_key":"projects/...","sha256":"<sha256>","byte_size":1234,"content_type":"application/json","backup_path":"objects/projects/..."}
```

The original Artifact object key is preserved. Each object is checked against the PostgreSQL `artifacts` row when the backup is created, and the inventory records object count, total byte size, per-object SHA-256 and the inventory SHA-256.

## Manifest contract

The schema is [backup-manifest-v1.json](../contracts/schemas/backup-manifest-v1.json). It records:

- `manifest_version`, `backup_id`, UTC creation time, source Git SHA and schema revision;
- encrypted dump file name, SHA-256, byte size and encryption parameters;
- MinIO backend/bucket, inventory file, object count, total bytes and inventory SHA-256;
- only a fingerprint of the externally injected `SECRET_MASTER_KEY` and the required key version;
- mandatory post-restore policy: invalidate Sessions, revoke CI tokens and re-inject Worker Bearer;
- SHA-256 as the package integrity algorithm.

`manifest.sha256` is a sidecar checksum because a manifest cannot contain its own checksum without becoming self-referential.

## Operator commands

Run from the repository root. Backup output must be outside the repository, `.artifacts`, the MinIO Artifact bucket and application logs.

```powershell
$env:N7_BACKUP_ENCRYPTION_KEY = '<operator-managed-backup-key>'
$env:N7_SECRET_MASTER_KEY = '<same-key-used-by-the-source-service>'
python scripts/n7_backup.py `
  --database-url 'postgresql+psycopg://testops:<password>@127.0.0.1:5432/testops' `
  --compose-project enterprise-testops-platform `
  --compose-file docker-compose.yml

python scripts/n7_verify_backup.py D:\AI\runtime\testops-n7-backups\<backup-id> `
  --backup-encryption-key $env:N7_BACKUP_ENCRYPTION_KEY `
  --secret-master-key $env:N7_SECRET_MASTER_KEY
```

The tools print only status, IDs and counts. They do not print keys or object bodies.
