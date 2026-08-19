from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import cast

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, Header, HTTPException, Request
from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import CIServiceToken, Project, ProjectMember, User, UserSession

PLATFORM_ADMIN = "platform_admin"
PROJECT_ADMIN = "project_admin"
TESTER = "tester"
VIEWER = "viewer"
PROJECT_ROLES = {PROJECT_ADMIN, TESTER, VIEWER}
PASSWORD_HASHER = PasswordHasher()
_LOCAL_LOGIN_FAILURES: dict[str, list[float]] = {}


@dataclass(frozen=True)
class Identity:
    user_id: str
    username: str
    platform_role: str | None
    session_id: str
    auth_source: str = "local"

    @property
    def is_platform_admin(self) -> bool:
        return self.platform_role == PLATFORM_ADMIN


@dataclass(frozen=True)
class CIIdentity:
    token_id: str
    project_id: str
    name: str
    scopes: frozenset[str]


def _unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="authentication required")


def _forbidden() -> HTTPException:
    return HTTPException(status_code=403, detail="permission denied")


def hash_password(password: str) -> str:
    return PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    if not password_hash:
        return False
    try:
        return PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def _rate_key(username: str) -> str:
    return f"testops:auth:failure:{hashlib.sha256(username.lower().encode()).hexdigest()}"


def login_allowed(username: str) -> bool:
    settings = get_settings()
    if settings.execution_mode == "celery":
        try:
            client = Redis.from_url(settings.celery_broker_url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
            count = int(cast(str | None, client.get(_rate_key(username))) or 0)
            client.close()
            return count < settings.auth_rate_limit_attempts
        except Exception as exc:
            raise HTTPException(status_code=503, detail="authentication service unavailable") from exc
    cutoff = time.monotonic() - settings.auth_rate_limit_window_seconds
    failures = [item for item in _LOCAL_LOGIN_FAILURES.get(username.lower(), []) if item >= cutoff]
    _LOCAL_LOGIN_FAILURES[username.lower()] = failures
    return len(failures) < settings.auth_rate_limit_attempts


def record_login_failure(username: str) -> None:
    settings = get_settings()
    if settings.execution_mode == "celery":
        try:
            client = Redis.from_url(settings.celery_broker_url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
            key = _rate_key(username)
            count = client.incr(key)
            if count == 1:
                client.expire(key, settings.auth_rate_limit_window_seconds)
            client.close()
            return
        except Exception as exc:
            raise HTTPException(status_code=503, detail="authentication service unavailable") from exc
    _LOCAL_LOGIN_FAILURES.setdefault(username.lower(), []).append(time.monotonic())


def clear_login_failures(username: str) -> None:
    settings = get_settings()
    if settings.execution_mode == "celery":
        try:
            client = Redis.from_url(settings.celery_broker_url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
            client.delete(_rate_key(username))
            client.close()
        except Exception as exc:
            raise HTTPException(status_code=503, detail="authentication service unavailable") from exc
    _LOCAL_LOGIN_FAILURES.pop(username.lower(), None)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def create_session(db: Session, user: User) -> tuple[UserSession, str, str]:
    raw_token = secrets.token_urlsafe(32)
    raw_csrf = secrets.token_urlsafe(24)
    created = _utcnow()
    session = UserSession(
        user_id=user.id,
        token_hash=_digest(raw_token),
        csrf_token_hash=_digest(raw_csrf),
        expires_at=created + timedelta(seconds=get_settings().session_ttl_seconds),
        created_at=created,
        last_seen_at=created,
    )
    db.add(session)
    db.flush()
    return session, raw_token, raw_csrf


def _identity_from_token(db: Session, raw_token: str | None) -> Identity:
    if not raw_token:
        raise _unauthorized()
    session = db.scalar(select(UserSession).where(UserSession.token_hash == _digest(raw_token)))
    if session is None or session.revoked_at is not None or _aware(session.expires_at) <= _utcnow():
        raise _unauthorized()
    user = db.get(User, session.user_id)
    if user is None or not user.active:
        raise _unauthorized()
    session.last_seen_at = _utcnow()
    db.commit()
    source = "oidc" if user.oidc_issuer and user.oidc_subject else "local"
    return Identity(user_id=user.id, username=user.username, platform_role=user.platform_role, session_id=session.id, auth_source=source)


def actor_from_headers(
    request: Request,
    db: Session = Depends(get_db),
) -> Identity:
    """Compatibility dependency name retained; headers are never an auth source."""
    return _identity_from_token(db, request.cookies.get(get_settings().session_cookie_name))


def current_identity(request: Request, db: Session = Depends(get_db)) -> Identity:
    return _identity_from_token(db, request.cookies.get(get_settings().session_cookie_name))


def require_platform_admin(identity: Identity = Depends(current_identity)) -> Identity:
    if not identity.is_platform_admin:
        raise _forbidden()
    return identity


def get_project_role(db: Session, project_id: str, identity: Identity) -> str | None:
    if identity.is_platform_admin:
        return PLATFORM_ADMIN
    member = db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == identity.user_id,
        )
    )
    return member.role if member is not None and member.role in PROJECT_ROLES else None


def require_project(
    db: Session,
    project_id: str,
    identity: Identity,
    allowed_roles: set[str] | None = None,
) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    role = get_project_role(db, project_id, identity)
    if role is None or (allowed_roles is not None and role not in allowed_roles):
        raise _forbidden()
    return project


def require_member_read(db: Session, project_id: str, identity: Identity) -> Project:
    return require_project(db, project_id, identity, {PLATFORM_ADMIN, PROJECT_ADMIN, TESTER, VIEWER})


def require_project_admin(db: Session, project_id: str, identity: Identity) -> Project:
    return require_project(db, project_id, identity, {PLATFORM_ADMIN, PROJECT_ADMIN})


def require_case_write(db: Session, project_id: str, identity: Identity) -> Project:
    return require_project(db, project_id, identity, {PLATFORM_ADMIN, PROJECT_ADMIN, TESTER})


def require_audit_read(db: Session, project_id: str, identity: Identity) -> Project:
    return require_project(db, project_id, identity, {PLATFORM_ADMIN, PROJECT_ADMIN})


def service_token(
    authorization: str | None = Header(default=None),
) -> None:
    expected = get_settings().worker_service_token
    if not expected or authorization != f"Bearer {expected}":
        raise HTTPException(status_code=401, detail="service authentication required")


def ci_token(
    project_id: str | None = None,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> CIIdentity:
    if not authorization or not authorization.startswith("Bearer "):
        raise _unauthorized()
    raw_token = authorization[7:].strip()
    if not raw_token:
        raise _unauthorized()
    token = db.scalar(select(CIServiceToken).where(CIServiceToken.token_hash == _digest(raw_token)))
    if token is None or token.revoked_at is not None or (token.expires_at is not None and _aware(token.expires_at) <= _utcnow()):
        raise _unauthorized()
    if project_id is not None and token.project_id != project_id:
        raise _forbidden()
    token.last_used_at = _utcnow()
    db.commit()
    return CIIdentity(token_id=token.id, project_id=token.project_id, name=token.name, scopes=frozenset(json.loads(token.scopes_json)))


def require_ci_scope(identity: CIIdentity, scope: str) -> CIIdentity:
    if scope not in identity.scopes:
        raise _forbidden()
    return identity
