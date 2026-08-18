from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.auth import hash_password
from backend.app.db import SessionLocal
from backend.app.models import User


@pytest.fixture(autouse=True)
def isolate_artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARTIFACT_ROOT", str(tmp_path / "artifacts"))


@pytest.fixture(autouse=True)
def translate_legacy_test_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep N1 test calls readable while exercising real session auth underneath."""
    original_request = TestClient.request

    def request_with_session(self: TestClient, method: str, url: str, **kwargs: object):
        headers = dict(kwargs.get("headers") or {})
        actor = headers.pop("x-actor", None)
        if actor and "/auth/login" not in url:
            db = SessionLocal()
            try:
                user = db.scalar(select(User).where(User.username == actor))
                if user is None:
                    user = User(username=actor, password_hash=hash_password("test-password-123"), platform_role="platform_admin" if actor == "alice" else None, active=True)
                    db.add(user)
                    db.commit()
            finally:
                db.close()
            original_request(self, "POST", "/api/v1/auth/login", json={"username": actor, "password": "test-password-123"})
        kwargs["headers"] = headers
        return original_request(self, method, url, **kwargs)

    monkeypatch.setattr(TestClient, "request", request_with_session)
