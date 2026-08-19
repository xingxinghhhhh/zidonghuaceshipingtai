# N7 backup and restore runbook

## Scope

This runbook covers a one-time logical backup and restore rehearsal for the local Docker Compose PoC. It does not provide HA, replication, PITR, distributed MinIO, multi-region DR, cloud backup, scheduling, or external alerting.

## Safety rules

1. Use two separate operator-managed values:
   - `SECRET_MASTER_KEY`: decrypts EnvironmentSecret after restore.
   - `N7_BACKUP_ENCRYPTION_KEY`: encrypts/decrypts the PostgreSQL dump.
2. Never put either value in Git, the manifest, the Artifact API, application logs or the backup package.
3. Always use a backup directory outside `D:\AI\enterprise-testops-platform`.
4. Never run `docker compose down -v` against the development project. The restore tool requires a project name beginning with `testops-n7-` and cleans only that explicit project.

## Backup

1. Confirm the source Compose services are healthy and the source database URL is reachable.
2. Export the two keys in the operator shell without echoing them into logs.
3. Run `python scripts/n7_backup.py` with the source Compose project and host database URL.
4. Run `python scripts/n7_verify_backup.py` with both external keys.
5. Keep the resulting package as restricted operational data; do not upload it to TestOps.

The backup command fails closed when PostgreSQL cannot be dumped, MinIO cannot be read, a database Artifact has no matching object, an object hash differs, a manifest cannot be written, or a required key is absent.

## Isolated restore rehearsal

Use a new work directory and project name, for example:

```powershell
$restoreRoot = Join-Path $env:TEMP 'testops-n7-restore-01'
python scripts/n7_restore.py `
  D:\AI\runtime\testops-n7-backups\<backup-id> `
  --work-dir $restoreRoot `
  --project-name testops-n7-restore-01 `
  --compose-file docker-compose.yml `
  --backup-encryption-key $env:N7_BACKUP_ENCRYPTION_KEY `
  --secret-master-key $env:N7_SECRET_MASTER_KEY
```

The restore order is deliberately staged:

1. Create isolated PostgreSQL, Redis and MinIO resources.
2. Restore the encrypted PostgreSQL logical dump.
3. Restore MinIO objects under their original keys.
4. Verify Manifest, dump, inventory, database Artifact metadata, object SHA/size and Secret decryption.
5. Revoke all restored Sessions and CI tokens.
6. Generate and inject a new Worker Bearer value; the old value is never restored.
7. Only after every check succeeds, start API, Worker, Web and Prometheus.
8. Check `/healthz`, `/readyz`, historical reports, Artifact downloads, diagnostics and RBAC.

If any check fails, API/Worker/Web/Prometheus are not started. If business services are already running, readiness must remain unavailable until validation completes; the tool never treats a partially restored environment as ready.

The tool validates that an old Session returns `401` and an old CI token returns `401` when those values are supplied through environment variables. It registers a Worker with the new Bearer and scans API/Worker logs for injected credentials.

## Failure drills

Copy the backup package to a temporary test directory and independently inject:

- a changed `manifest.json` or `manifest.sha256`;
- a changed encrypted dump or wrong backup key;
- a missing or changed object;
- a missing or wrong `SECRET_MASTER_KEY`;
- no new Worker Bearer.

Every drill must fail before business services become ready. Do not mutate the source Compose resources while testing these cases.

## Cleanup

Without `--keep`, `n7_restore.py` removes only its explicitly validated `testops-n7-*` Compose project, temporary override file and temporary work directory. The source project and its named volumes are not addressed.

## Acceptance evidence

Record the command output and the final package/restore summary in `docs/n7-backup-restore-evidence.md`. Do not record keys, cookies, tokens, passwords, Secret values or object bodies.
