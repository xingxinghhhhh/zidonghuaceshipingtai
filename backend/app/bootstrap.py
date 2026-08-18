from __future__ import annotations

import argparse
import getpass
import sys

from sqlalchemy import select

from .auth import PROJECT_ADMIN, hash_password
from .config import get_settings
from .db import SessionLocal, init_db
from .models import Project, ProjectMember, User


def bootstrap_platform_admin(username: str, password: str) -> User:
    settings = get_settings()
    if len(password) < settings.password_min_length:
        raise ValueError(f"password must be at least {settings.password_min_length} characters")
    init_db()
    db = SessionLocal()
    try:
        user = db.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(username=username, password_hash=hash_password(password), platform_role="platform_admin", active=True)
            db.add(user)
            db.flush()
        else:
            user.password_hash = hash_password(password)
            user.platform_role = "platform_admin"
            user.active = True
        for project in db.scalars(select(Project).where(Project.owner_actor == username)):
            project.owner_user_id = user.id
            member = db.scalar(select(ProjectMember).where(ProjectMember.project_id == project.id, ProjectMember.user_id == user.id))
            if member is None:
                db.add(ProjectMember(project_id=project.id, user_id=user.id, role=PROJECT_ADMIN))
        db.commit()
        db.refresh(user)
        return user
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or update the first local platform administrator.")
    parser.add_argument("--username", required=True)
    parser.add_argument("--password-stdin", action="store_true", help="read the password from stdin")
    args = parser.parse_args()
    password = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else getpass.getpass("Password: ")
    bootstrap_platform_admin(args.username, password)
    print(f"platform admin ready: {args.username}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
