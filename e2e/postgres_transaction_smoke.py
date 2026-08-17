"""Prove a failed PostgreSQL transaction leaves no partial project row."""

from __future__ import annotations

import os
from uuid import uuid4

import psycopg


def main() -> None:
    url = os.getenv(
        "TESTOPS_POSTGRES_URL",
        "postgresql://testops:testops_dev_only@postgres:5432/testops",
    )
    project_id = str(uuid4())
    try:
        with psycopg.connect(url) as connection:
            try:
                with connection.transaction(), connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO projects (id, name, owner_actor, created_at)
                        VALUES (%s, %s, %s, now())
                        """,
                        (project_id, "transaction-rollback-probe", "smoke"),
                    )
                    cursor.execute(
                        """
                        INSERT INTO environments
                            (id, project_id, name, base_url, variables_json, enabled, created_at)
                        VALUES (%s, %s, %s, %s, %s, %s, now())
                        """,
                        (
                            str(uuid4()),
                            "missing-project-for-rollback",
                            "invalid",
                            "http://invalid",
                            "{}",
                            True,
                        ),
                    )
            except psycopg.Error:
                pass

            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM projects WHERE id = %s", (project_id,))
                remaining = cursor.fetchone()[0]
    finally:
        pass

    result = {
        "probe_project_id": project_id,
        "partial_project_rows_after_failure": remaining,
        "rollback_verified": remaining == 0,
    }
    print(result)
    if remaining != 0:
        raise SystemExit("transaction rollback failed")


if __name__ == "__main__":
    main()
