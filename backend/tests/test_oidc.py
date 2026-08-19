from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from backend.app import oidc
from backend.app.config import Settings
from backend.app.db import SessionLocal
from backend.app.models import Project, ProjectMember, User


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "auth_mode": "oidc",
        "celery_broker_url": "redis://localhost:6379/0",
        "oidc_issuer_url": "https://idp.example.internal",
        "oidc_client_id": "testops",
        "oidc_client_secret": "client-secret",
        "oidc_allowed_audience": "testops",
        "oidc_redirect_uri": "https://testops.example.internal/api/v1/auth/oidc/callback",
        "oidc_post_logout_redirect_uri": "https://testops.example.internal/login",
        "oidc_project_role_map": "{}",
    }
    values.update(overrides)
    return Settings(**values)


def test_oidc_token_validates_issuer_audience_nonce_and_signature(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = "rotation-a"
    current = _settings()
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "iss": current.oidc_issuer_url,
            "sub": "subject-a",
            "aud": current.oidc_allowed_audience,
            "exp": now + timedelta(minutes=5),
            "iat": now,
            "nbf": now,
            "nonce": "nonce-a",
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "rotation-a"},
    )
    discovery = oidc.OIDCDiscovery("https://idp/authorize", "https://idp/token", "https://idp/jwks", None)
    monkeypatch.setattr(oidc, "_jwks", lambda _discovery, _settings: [public_jwk])
    claims = oidc._verify_id_token(token, discovery, "nonce-a", current)
    assert claims["sub"] == "subject-a"


def test_oidc_subject_mapping_is_stable_and_group_roles_are_explicit() -> None:
    project_id = str(uuid4())
    current = _settings(oidc_project_role_map=json.dumps({"platform_admin": ["ops"], "projects": {project_id: {"tester": ["qa"]}}}))
    db = SessionLocal()
    try:
        db.add(Project(id=project_id, name="oidc-test", owner_actor="system"))
        db.commit()
        claims = {"iss": current.oidc_issuer_url, "sub": "stable-sub", "groups": ["qa"], "roles": ["ops"]}
        first = oidc.sync_identity(db, claims, current)
        db.commit()
        second = oidc.sync_identity(db, claims, current)
        db.commit()
        assert first.id == second.id
        assert second.platform_role == "platform_admin"
        member = db.scalar(select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == second.id))
        assert member is not None
        assert member.role == "tester"
        assert member.assignment_source == "oidc"
    finally:
        user = db.scalar(select(User).where(User.oidc_subject == "stable-sub"))
        if user is not None:
            db.query(ProjectMember).filter(ProjectMember.user_id == user.id).delete()
            db.delete(user)
        db.query(Project).filter(Project.id == project_id).delete()
        db.commit()
        db.close()


def test_oidc_group_removal_does_not_delete_local_membership() -> None:
    project_id = str(uuid4())
    current = _settings(oidc_project_role_map=json.dumps({"projects": {project_id: {"tester": ["qa"]}}}))
    db = SessionLocal()
    try:
        db.add(Project(id=project_id, name="oidc-local-member", owner_actor="system"))
        db.commit()
        user = oidc.sync_identity(db, {"sub": "local-protection", "groups": ["qa"]}, current)
        db.commit()
        member = db.scalar(select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user.id))
        assert member is not None
        member.assignment_source = "local"
        db.commit()
        oidc.sync_identity(db, {"sub": "local-protection", "groups": []}, current)
        db.commit()
        preserved = db.scalar(select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user.id))
        assert preserved is not None and preserved.assignment_source == "local"
    finally:
        user = db.scalar(select(User).where(User.oidc_subject == "local-protection"))
        if user is not None:
            db.query(ProjectMember).filter(ProjectMember.user_id == user.id).delete()
            db.delete(user)
        db.query(Project).filter(Project.id == project_id).delete()
        db.commit()
        db.close()
