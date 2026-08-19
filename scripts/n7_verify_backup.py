"""Read-only verification for a backup-manifest-v1 package."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

try:
    from n7_common import N7Error, database_artifacts, verify_package
except ModuleNotFoundError:  # pragma: no cover - package import convenience
    from scripts.n7_common import N7Error, database_artifacts, verify_package


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--backup-encryption-key", default=os.getenv("N7_BACKUP_ENCRYPTION_KEY"))
    parser.add_argument("--secret-master-key", default=os.getenv("N7_SECRET_MASTER_KEY") or os.getenv("SECRET_MASTER_KEY"))
    parser.add_argument("--database-url", help="Optional database URL for Artifact metadata cross-check")
    return parser.parse_args()


def verify(args: argparse.Namespace) -> dict[str, object]:
    package = args.package.resolve()
    result = verify_package(package, backup_key=args.backup_encryption_key, secret_key=args.secret_master_key)
    if args.database_url:
        current = database_artifacts(args.database_url)
        inventory = {str(row["object_key"]): row for row in result["objects"]}
        if set(current) != set(inventory):
            raise N7Error("database Artifact inventory differs from backup inventory")
        for key, record in current.items():
            expected = inventory[key]
            if record.sha256 != expected["sha256"] or record.byte_size != int(expected["byte_size"]):
                raise N7Error(f"database Artifact metadata differs from backup inventory: {key}")
    manifest = result["manifest"]
    return {
        "status": "passed",
        "backup_id": manifest["backup_id"],
        "object_count": manifest["object_store"]["object_count"],
        "dump_verified": True,
        "manifest_verified": True,
        "secret_key_checked": args.secret_master_key is not None,
    }


def main() -> int:
    try:
        print(json.dumps(verify(_parse_args()), ensure_ascii=False))
    except N7Error as exc:
        print(f"N7_VERIFY_FAILED: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
