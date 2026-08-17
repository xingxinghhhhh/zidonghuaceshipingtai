"""Create an intentionally stale running attempt and observe Celery Beat recovery."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg


def main() -> None:
    url = os.getenv("TESTOPS_POSTGRES_URL", "postgresql://testops:testops_dev_only@postgres:5432/testops")
    run_id = str(uuid4())
    attempt_id = str(uuid4())
    with psycopg.connect(url) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT p.id, e.id, v.id
                FROM projects p
                JOIN environments e ON e.project_id = p.id
                JOIN test_cases c ON c.project_id = p.id
                JOIN test_case_versions v ON v.test_case_id = c.id
                ORDER BY p.created_at
                LIMIT 1
                """
            )
            project_id, environment_id, version_id = cursor.fetchone()
            stale = datetime.now(timezone.utc) - timedelta(minutes=5)
            cursor.execute(
                """
                INSERT INTO test_runs
                    (id, project_id, environment_id, test_case_version_id, status, idempotency_key,
                     requested_by, executor_kind, timeout_seconds, created_at, updated_at)
                VALUES (%s, %s, %s, %s, 'running', %s, 'stale-smoke', 'api', 30, %s, %s)
                """,
                (run_id, project_id, environment_id, version_id, f"stale-{run_id}", stale, stale),
            )
            cursor.execute(
                """
                INSERT INTO test_attempts
                    (id, run_id, attempt_number, status, worker_id, lease_id, leased_at, heartbeat_at)
                VALUES (%s, %s, 1, 'running', 'dead-worker', %s, %s, %s)
                """,
                (attempt_id, run_id, str(uuid4()), stale, stale),
            )
        connection.commit()

        deadline = time.monotonic() + 15
        status = None
        error_code = None
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute("SELECT status FROM test_runs WHERE id = %s", (run_id,))
                status = cursor.fetchone()[0]
                cursor.execute("SELECT error_code FROM test_attempts WHERE id = %s", (attempt_id,))
                error_code = cursor.fetchone()[0]
            if status == "infra_error":
                break
            time.sleep(1)

    print({"run_id": run_id, "status": status, "error_code": error_code})
    if status != "infra_error" or error_code != "worker_lost":
        raise SystemExit("stale recovery failed")


if __name__ == "__main__":
    main()
