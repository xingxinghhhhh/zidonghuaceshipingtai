import json

from sqlalchemy.orm import Session

from .models import AuditEvent


def record(
    db: Session,
    *,
    actor: str,
    action: str,
    resource_type: str,
    resource_id: str,
    project_id: str | None = None,
    metadata: dict[str, object] | None = None,
) -> None:
    db.add(
        AuditEvent(
            actor=actor,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            project_id=project_id,
            metadata_json=json.dumps(metadata or {}, sort_keys=True),
        )
    )
