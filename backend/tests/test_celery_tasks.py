from datetime import datetime, timedelta, timezone

from backend.app.db import SessionLocal
from backend.app.execution import claim_run, heartbeat_attempt, recover_stale_runs
from backend.app.models import Environment, Project
from backend.app.models import TestAttempt as AttemptModel
from backend.app.models import TestCase as CaseModel
from backend.app.models import TestCaseVersion as VersionModel
from backend.app.models import TestRun as RunModel


def _queued_run() -> str:
    db = SessionLocal()
    project = Project(name="celery", owner_actor="alice")
    db.add(project)
    db.flush()
    environment = Environment(project_id=project.id, name="fixture", base_url="http://fixture:8010", variables_json="{}")
    case = CaseModel(project_id=project.id, name="health")
    db.add_all([environment, case])
    db.flush()
    version = VersionModel(test_case_id=case.id, version=1, schema_version="api-case-v1", payload_json='{"method":"GET","url":"/health"}')
    db.add(version)
    db.flush()
    run = RunModel(project_id=project.id, environment_id=environment.id, test_case_version_id=version.id, status="queued", idempotency_key="celery-test", requested_by="alice", executor_kind="api", timeout_seconds=30)
    db.add(run)
    db.flush()
    db.add(AttemptModel(run_id=run.id, attempt_number=1, status="queued"))
    db.commit()
    run_id = run.id
    db.close()
    return run_id


def test_claim_is_exclusive_and_heartbeat_is_owned() -> None:
    run_id = _queued_run()
    first_db = SessionLocal()
    first = claim_run(first_db, run_id, "worker-a")
    assert first is not None
    run, attempt, lease_id = first
    first_db.close()

    second_db = SessionLocal()
    assert claim_run(second_db, run_id, "worker-b") is None
    second_db.close()

    heartbeat_db = SessionLocal()
    assert heartbeat_attempt(heartbeat_db, run.id, attempt.id, "worker-a", lease_id) is True
    heartbeat_db.close()


def test_stale_lease_converges_to_worker_lost() -> None:
    run_id = _queued_run()
    db = SessionLocal()
    claimed = claim_run(db, run_id, "worker-a")
    assert claimed is not None
    db.close()

    stale_db = SessionLocal()
    attempt = stale_db.query(AttemptModel).filter(AttemptModel.run_id == run_id).one()
    old = datetime.now(timezone.utc) - timedelta(minutes=5)
    attempt.heartbeat_at = old
    attempt.leased_at = old
    stale_db.commit()
    assert recover_stale_runs(stale_db) == 1
    run = stale_db.query(RunModel).filter(RunModel.id == run_id).one()
    attempt = stale_db.query(AttemptModel).filter(AttemptModel.run_id == run_id).one()
    assert run.status == "infra_error"
    assert attempt.status == "infra_error"
    assert attempt.error_code == "worker_lost"
    stale_db.close()


def test_late_worker_cannot_claim_or_overwrite_terminal_run() -> None:
    run_id = _queued_run()
    db = SessionLocal()
    claimed = claim_run(db, run_id, "worker-a")
    assert claimed is not None
    run, attempt, _lease_id = claimed
    run.status = "infra_error"
    attempt.status = "infra_error"
    attempt.error_code = "worker_lost"
    db.commit()
    db.close()

    late_db = SessionLocal()
    assert claim_run(late_db, run_id, "worker-b") is None
    late_db.close()
