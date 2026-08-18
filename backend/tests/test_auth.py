from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.auth import hash_password
from backend.app.db import Base, SessionLocal, engine
from backend.app.main import app
from backend.app.models import User, UserSession


def setup_function() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    db.add(User(username="admin", password_hash=hash_password("admin-password-123"), platform_role="platform_admin", active=True))
    db.add(User(username="viewer", password_hash=hash_password("viewer-password-123"), active=True))
    db.commit()
    db.close()


def login(client: TestClient, username: str = "admin", password: str = "admin-password-123"):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


def test_unauthenticated_and_header_spoof_are_rejected() -> None:
    client = TestClient(app)
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.post("/api/v1/projects", json={"name": "blocked"}, headers={"x-actor": "admin", "x-role": "system_admin"}).status_code == 401


def test_login_me_logout_revokes_server_session() -> None:
    client = TestClient(app)
    response = login(client)
    assert response.status_code == 200
    assert response.json()["username"] == "admin"
    assert client.get("/api/v1/auth/me").status_code == 200
    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 401


def test_disabled_and_expired_sessions_are_rejected() -> None:
    client = TestClient(app)
    login(client, "viewer", "viewer-password-123")
    db = SessionLocal()
    user = db.query(User).filter(User.username == "viewer").one()
    user.active = False
    db.commit()
    db.close()
    assert client.get("/api/v1/auth/me").status_code == 401

    client = TestClient(app)
    login(client)
    db = SessionLocal()
    session = db.query(UserSession).join(User).filter(User.username == "admin").one()
    session.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    db.close()
    assert client.get("/api/v1/auth/me").status_code == 401


def test_session_database_stores_only_token_hash() -> None:
    client = TestClient(app)
    login(client)
    cookie = client.cookies.get("testops_session")
    db = SessionLocal()
    stored = db.query(UserSession).one()
    assert cookie is not None
    assert stored.token_hash != cookie
    assert len(stored.token_hash) == 64
    db.close()


def test_viewer_is_read_only_and_project_scoped() -> None:
    admin = TestClient(app)
    assert login(admin).status_code == 200
    project = admin.post("/api/v1/projects", json={"name": "RBAC"}).json()
    member = admin.post(f"/api/v1/projects/{project['id']}/members", json={"username": "viewer", "role": "viewer"})
    assert member.status_code == 200

    viewer = TestClient(app)
    assert login(viewer, "viewer", "viewer-password-123").status_code == 200
    assert viewer.get(f"/api/v1/projects/{project['id']}").status_code == 200
    assert viewer.post(f"/api/v1/projects/{project['id']}/test-cases", json={"name": "nope", "payload": {"method": "GET", "url": "/health"}}).status_code == 403
    assert viewer.post("/api/v1/projects", json={"name": "nope"}).status_code == 403
    assert viewer.get(f"/api/v1/projects/{project['id']}/audit").status_code == 403


def test_audit_uses_real_user_identity() -> None:
    client = TestClient(app)
    login(client)
    project = client.post("/api/v1/projects", json={"name": "audit"}).json()
    events = client.get(f"/api/v1/projects/{project['id']}/audit")
    assert events.status_code == 200
    assert events.json()[0]["actor"] == "admin"
    assert events.json()[0]["actor_user_id"] == project["owner_user_id"]
