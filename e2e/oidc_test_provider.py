"""Synthetic OIDC provider used only by the isolated OIDC Compose smoke."""

from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = os.environ.get("OIDC_PROVIDER_ISSUER", "http://127.0.0.1:8081").rstrip("/")
CLIENT_ID = os.environ.get("OIDC_PROVIDER_CLIENT_ID", "testops")
PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "synthetic-rotation-a"
PUBLIC_JWK = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(PRIVATE_KEY.public_key()))
PUBLIC_JWK["kid"] = KID
CODES: dict[str, dict[str, str]] = {}


def _json(handler: BaseHTTPRequestHandler, status: int, body: dict[str, object]) -> None:
    encoded = json.dumps(body, separators=(",", ":")).encode()
    handler.send_response(status)
    handler.send_header("content-type", "application/json")
    handler.send_header("content-length", str(len(encoded)))
    handler.end_headers()
    handler.wfile.write(encoded)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/healthz":
            _json(self, 200, {"status": "ok"})
            return
        if parsed.path == "/.well-known/openid-configuration":
            _json(self, 200, {"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize", "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/jwks"})
            return
        if parsed.path == "/jwks":
            _json(self, 200, {"keys": [PUBLIC_JWK]})
            return
        if parsed.path == "/authorize":
            query = parse_qs(parsed.query)
            required = {name: query.get(name, [""])[0] for name in ("redirect_uri", "state", "nonce", "code_challenge", "client_id")}
            if required["client_id"] != CLIENT_ID or not all(required.values()):
                _json(self, 400, {"error": "invalid_request"})
                return
            code = secrets.token_urlsafe(20)
            CODES[code] = {"nonce": required["nonce"], "code_challenge": required["code_challenge"]}
            target = urlparse(required["redirect_uri"])
            params = parse_qs(target.query)
            params.update({"code": [code], "state": [required["state"]]})
            location = urlunparse(target._replace(query=urlencode(params, doseq=True)))
            self.send_response(302)
            self.send_header("location", location)
            self.end_headers()
            return
        _json(self, 404, {"error": "not_found"})

    def do_POST(self) -> None:
        if urlparse(self.path).path != "/token":
            _json(self, 404, {"error": "not_found"})
            return
        length = int(self.headers.get("content-length", "0"))
        values = parse_qs(self.rfile.read(length).decode())
        code = values.get("code", [""])[0]
        record = CODES.pop(code, None)
        if record is None or values.get("client_id", [""])[0] != CLIENT_ID:
            _json(self, 400, {"error": "invalid_grant"})
            return
        verifier = values.get("code_verifier", [""])[0]
        import base64
        import hashlib
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        if challenge != record["code_challenge"]:
            _json(self, 400, {"error": "invalid_grant"})
            return
        now = datetime.now(timezone.utc)
        token = jwt.encode({"iss": ISSUER, "sub": "synthetic-compose-user", "aud": CLIENT_ID, "exp": now + timedelta(minutes=5), "iat": now, "nonce": record["nonce"], "groups": ["testers"]}, PRIVATE_KEY, algorithm="RS256", headers={"kid": KID})
        _json(self, 200, {"id_token": token, "token_type": "Bearer"})

    def log_message(self, _format: str, *_args: object) -> None:
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("OIDC_PROVIDER_PORT", "8081"))), Handler).serve_forever()
