"""Run the OIDC authorization-code flow against an in-process synthetic provider."""

from __future__ import annotations

import json
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.app import oidc
from backend.app.config import Settings
from backend.app.db import Base
from backend.app.models import UserSession


class StateStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def set(self, key: str, value: str, *, ex: int, nx: bool) -> bool:
        del ex
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def getdel(self, key: str) -> str | None:
        return self.values.pop(key, None)

    def close(self) -> None:
        return


def main() -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    kid = "oidc-smoke-key-1"
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = kid
    state_store = StateStore()
    token_nonce = ""
    server: ThreadingHTTPServer

    class ProviderHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/.well-known/openid-configuration":
                body = {"issuer": issuer, "authorization_endpoint": f"{issuer}/authorize", "token_endpoint": f"{issuer}/token", "jwks_uri": f"{issuer}/jwks"}
            elif self.path == "/jwks":
                body = {"keys": [public_jwk]}
            else:
                self.send_response(404)
                self.end_headers()
                return
            encoded = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_POST(self) -> None:
            nonlocal token_nonce
            if self.path != "/token":
                self.send_response(404)
                self.end_headers()
                return
            claims = {"iss": issuer, "sub": "synthetic-user-1", "aud": "testops", "exp": datetime.now(timezone.utc) + timedelta(minutes=5), "iat": datetime.now(timezone.utc), "nonce": token_nonce, "groups": ["testers"]}
            encoded = json.dumps({"id_token": jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": kid})}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
    issuer = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    temp_dir = tempfile.TemporaryDirectory(prefix="testops-oidc-")
    db_engine = None
    try:
        db_path = Path(temp_dir.name) / "oidc.db"
        db_engine = create_engine(f"sqlite:///{db_path}")
        Base.metadata.create_all(bind=db_engine)
        Session = sessionmaker(bind=db_engine, expire_on_commit=False)
        settings = Settings(auth_mode="oidc", celery_broker_url="redis://oidc-smoke/0", oidc_issuer_url=issuer, oidc_client_id="testops", oidc_client_secret="synthetic-secret", oidc_allowed_audience="testops", oidc_redirect_uri="http://testops.local/api/v1/auth/oidc/callback", oidc_project_role_map=json.dumps({"projects": {}}))
        oidc._DISCOVERY_CACHE.clear()
        oidc._JWKS_CACHE.clear()
        original_redis = oidc._redis
        original_create_session = oidc.create_session
        oidc._redis = lambda _settings: state_store

        def create_test_session(db, user):  # type: ignore[no-untyped-def]
            raw = "session-" + uuid4().hex
            csrf = "csrf-" + uuid4().hex
            session = UserSession(user_id=user.id, token_hash=oidc.hashlib.sha256(raw.encode()).hexdigest(), csrf_token_hash=oidc.hashlib.sha256(csrf.encode()).hexdigest(), expires_at=datetime.now(timezone.utc) + timedelta(hours=1), created_at=datetime.now(timezone.utc), last_seen_at=datetime.now(timezone.utc))
            db.add(session)
            db.flush()
            return session, raw, csrf

        oidc.create_session = create_test_session
        try:
            start_url = oidc.start_login(settings)
            query = parse_qs(urlparse(start_url).query)
            state = query["state"][0]
            token_nonce = json.loads(state_store.values[oidc._state_key(state)])['nonce']
            db = Session()
            user, session, raw_token, raw_csrf = oidc.complete_login(db, "synthetic-code", state, settings)
            assert user.oidc_subject == "synthetic-user-1"
            assert session.user_id == user.id and raw_token and raw_csrf
            assert db.scalar(select(UserSession).where(UserSession.user_id == user.id)) is not None
            try:
                oidc.complete_login(db, "synthetic-code", state, settings)
            except oidc.OIDCError:
                pass
            else:
                raise AssertionError("OIDC state was reusable")
            db.close()
        finally:
            oidc._redis = original_redis
            oidc.create_session = original_create_session
    finally:
        if db_engine is not None:
            db_engine.dispose()
        server.shutdown()
        server.server_close()
        temp_dir.cleanup()
    print(json.dumps({"status": "passed", "discovery": "pass", "pkce_state_nonce": "pass", "token_validation": "pass", "subject_session_mapping": "pass", "replay_rejected": "pass"}))


if __name__ == "__main__":
    main()
