from fastapi import Header, HTTPException
from sqlalchemy.orm import Session

from .models import Project


def actor_from_headers(
    x_actor: str | None = Header(default=None),
    x_role: str | None = Header(default=None),
) -> tuple[str, str]:
    return x_actor or "local-admin", x_role or "project_admin"


def require_project(db: Session, project_id: str, actor: str, role: str) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    if project.owner_actor != actor and role != "system_admin":
        raise HTTPException(status_code=403, detail="project access denied")
    return project
